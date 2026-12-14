// Reports typed references from selected Go test files and declarations in the
// corresponding source packages. Only build metadata and type information are
// read; this program never executes the tests.
package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"go/ast"
	"go/format"
	"go/importer"
	"go/parser"
	"go/token"
	"go/types"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"sort"
	"strings"
)

type listedPackage struct {
	Dir, ImportPath, Export, ForTest string
	GoFiles, CgoFiles                []string
	ImportMap                        map[string]string
}

type symbol struct {
	Package, Name, Declaration string
	Public                     bool
}

type report struct {
	Declarations map[string]symbol   `json:"declarations"`
	References   map[string][]symbol `json:"references"`
	Unresolved   map[string][]string `json:"unresolved"`
}

type loader struct {
	root     string
	files    *token.FileSet
	metadata map[string]listedPackage
	packages map[string]*types.Package
	external types.Importer
	owners   map[types.Object]string
	typeDecl map[*types.TypeName]string
	result   report
	selected map[string]bool
}

type imports struct {
	*loader
	meta listedPackage
}

func (i imports) Import(path string) (*types.Package, error) {
	if mapped := i.meta.ImportMap[path]; mapped != "" {
		path = mapped
	}
	return i.load(path)
}

func (l *loader) local(m listedPackage) bool {
	rel, err := filepath.Rel(l.root, m.Dir)
	return err == nil && filepath.IsLocal(rel)
}

func (l *loader) load(path string) (*types.Package, error) {
	if path == "unsafe" {
		return types.Unsafe, nil
	}
	if pkg := l.packages[path]; pkg != nil {
		return pkg, nil
	}
	meta := l.metadata[path]
	if !l.local(meta) {
		return l.external.Import(path)
	}
	if len(meta.CgoFiles) > 0 {
		return nil, fmt.Errorf("cannot check Go names in local cgo package %s", path)
	}

	var files []*ast.File
	selected := make(map[*ast.File]string)
	for _, filename := range append(meta.GoFiles, meta.CgoFiles...) {
		full := filepath.Join(meta.Dir, filename)
		file, err := parser.ParseFile(l.files, full, nil, parser.SkipObjectResolution)
		if err != nil {
			return nil, err
		}
		files = append(files, file)
		if relative, err := filepath.Rel(l.root, full); err == nil && l.selected[relative] {
			selected[file] = relative
		}
	}
	info := &types.Info{Defs: map[*ast.Ident]types.Object{}, Uses: map[*ast.Ident]types.Object{}}
	packagePath := strings.SplitN(path, " [", 2)[0]
	cfg := types.Config{
		Importer: imports{l, meta}, FakeImportC: true,
		Sizes: types.SizesFor("gc", runtime.GOARCH),
	}
	if arch := os.Getenv("GOARCH"); arch != "" {
		cfg.Sizes = types.SizesFor("gc", arch)
	}
	// A package necessarily imports only earlier nodes. Refuse cycles instead
	// of recursing into a tree that go list -e could not describe correctly.
	l.packages[path] = types.NewPackage(packagePath, "")
	pkg, err := cfg.Check(packagePath, l.files, files, info)
	if err != nil {
		return nil, err
	}
	l.packages[path] = pkg
	for _, file := range files {
		for _, decl := range file.Decls {
			group, ok := decl.(*ast.GenDecl)
			if !ok || group.Tok != token.TYPE {
				continue
			}
			for _, entry := range group.Specs {
				spec := entry.(*ast.TypeSpec)
				obj := info.Defs[spec.Name].(*types.TypeName)
				var syntax bytes.Buffer
				if err := format.Node(&syntax, l.files, spec); err != nil {
					return nil, err
				}
				l.typeDecl[obj] = "type " + syntax.String()
				// A declaration like `type Z Base` reuses Base's fields
				// and cannot claim ownership of them.
				switch ast.Unparen(spec.Type).(type) {
				case *ast.StructType:
					underlying := obj.Type().Underlying().(*types.Struct)
					for idx := 0; idx < underlying.NumFields(); idx++ {
						l.owners[underlying.Field(idx)] = obj.Name()
					}
				case *ast.InterfaceType:
					underlying := obj.Type().Underlying().(*types.Interface)
					for idx := 0; idx < underlying.NumExplicitMethods(); idx++ {
						l.owners[underlying.ExplicitMethod(idx)] = obj.Name()
					}
				}
			}
		}
	}
	for _, obj := range info.Defs {
		if sym, ok := l.describe(obj); ok {
			l.result.Declarations[sym.Package+"."+sym.Name] = sym
		}
	}
	for file, name := range selected {
		l.result.References[name] = []symbol{}
		seen := map[string]bool{}
		ast.Inspect(file, func(node ast.Node) bool {
			id, ok := node.(*ast.Ident)
			if !ok {
				return true
			}
			obj := info.Uses[id]
			sym, ok := l.describe(obj)
			if ok && !seen[sym.Package+"."+sym.Name] {
				l.result.References[name] = append(l.result.References[name], sym)
				seen[sym.Package+"."+sym.Name] = true
			} else if !ok && l.unownedMember(obj) {
				l.result.Unresolved[name] = append(l.result.Unresolved[name], fmt.Sprintf("%s: cannot check member %s without a declaration owner", l.files.Position(id.Pos()), id.Name))
			} else if obj != nil && obj.Pkg() != nil && obj.Pkg().Path() == "reflect" && (id.Name == "FieldByName" || id.Name == "MethodByName" || id.Name == "FieldByNameFunc") {
				l.result.Unresolved[name] = append(l.result.Unresolved[name], fmt.Sprintf("%s: reflect.%s", l.files.Position(id.Pos()), id.Name))
			}
			return true
		})
		sort.Slice(l.result.References[name], func(i, j int) bool {
			a, b := l.result.References[name][i], l.result.References[name][j]
			return a.Package+"."+a.Name < b.Package+"."+b.Name
		})
	}
	return pkg, nil
}

func (l *loader) unownedMember(obj types.Object) bool {
	if obj == nil || obj.Pkg() == nil || !l.local(l.metadata[obj.Pkg().Path()]) {
		return false
	}
	if strings.HasSuffix(l.files.Position(obj.Pos()).Filename, "_test.go") {
		return false
	}
	switch obj := obj.(type) {
	case *types.Var:
		return obj.IsField()
	case *types.Func:
		return obj.Type().(*types.Signature).Recv() != nil
	}
	return false
}

func (l *loader) describe(obj types.Object) (symbol, bool) {
	if obj == nil || obj.Pkg() == nil {
		return symbol{}, false
	}
	// Selectors on instantiated generic types can refer to copies of the
	// declared field or method. Compare against the original declaration.
	switch instance := obj.(type) {
	case *types.Var:
		obj = instance.Origin()
	case *types.Func:
		obj = instance.Origin()
	}
	pkg := obj.Pkg().Path()
	if !l.local(l.metadata[pkg]) {
		return symbol{}, false
	}
	position := l.files.Position(obj.Pos())
	if strings.HasSuffix(position.Filename, "_test.go") || position.Filename == "_localgauge_names/main.go" {
		return symbol{}, false
	}
	owner := l.owners[obj]
	name := obj.Name()
	public := obj.Exported()
	qualify := func(p *types.Package) string {
		if p == obj.Pkg() {
			return ""
		}
		return p.Name()
	}
	declaration := ""
	switch obj := obj.(type) {
	case *types.Func:
		sig := obj.Type().(*types.Signature)
		if receiver := sig.Recv(); receiver != nil && owner == "" {
			typ := receiver.Type()
			if ptr, ok := typ.(*types.Pointer); ok {
				typ = ptr.Elem()
			}
			if named, ok := types.Unalias(typ).(*types.Named); ok {
				owner = named.Obj().Name()
			}
		}
		prefix := "func "
		if owner != "" {
			if sig.Recv() == nil {
				prefix += "(" + owner + ") "
			} else {
				prefix += "(" + types.TypeString(sig.Recv().Type(), qualify) + ") "
			}
		}
		declaration = prefix + name + strings.TrimPrefix(types.TypeString(sig, qualify), "func")
	case *types.TypeName:
		if obj.Parent() != obj.Pkg().Scope() {
			return symbol{}, false
		}
		declaration = l.typeDecl[obj]
	case *types.Var:
		if owner != "" {
			declaration = owner + "." + name + " " + types.TypeString(obj.Type(), qualify)
		} else if obj.Parent() == obj.Pkg().Scope() {
			declaration = "var " + name + " " + types.TypeString(obj.Type(), qualify)
		}
	case *types.Const:
		if obj.Parent() == obj.Pkg().Scope() {
			declaration = "const " + name + " " + types.TypeString(obj.Type(), qualify)
		}
	}
	if owner != "" {
		public = public && ast.IsExported(owner)
		name = owner + "." + name
	}
	if declaration == "" || obj.Parent() != obj.Pkg().Scope() && owner == "" {
		return symbol{}, false
	}
	for _, part := range strings.Split(pkg, "/") {
		if part == "internal" {
			public = false
		}
	}
	return symbol{pkg, name, declaration, public}, true
}

type request struct {
	Packages []string
	Files    []string
	Tags     string
}

func run() error {
	var input request
	if err := json.NewDecoder(os.Stdin).Decode(&input); err != nil {
		return err
	}
	root, err := os.Getwd()
	if err != nil {
		return err
	}
	l := loader{root: root, files: token.NewFileSet(), metadata: map[string]listedPackage{}, packages: map[string]*types.Package{}, owners: map[types.Object]string{}, typeDecl: map[*types.TypeName]string{}, result: report{
		map[string]symbol{}, map[string][]symbol{}, map[string][]string{},
	}, selected: map[string]bool{}}
	for _, name := range input.Files {
		l.selected[name] = true
	}
	args := []string{"list", "-e", "-deps", "-export", "-json"}
	if len(input.Files) > 0 {
		args = append(args, "-test")
	}
	if input.Tags != "" {
		args = append(args, "-tags", input.Tags)
	}
	cmd := exec.Command("go", append(args, input.Packages...)...)
	cmd.Stderr = os.Stderr
	data, err := cmd.Output()
	if err != nil {
		return err
	}
	decoder := json.NewDecoder(strings.NewReader(string(data)))
	for decoder.More() {
		var p listedPackage
		if err := decoder.Decode(&p); err != nil {
			return err
		}
		l.metadata[p.ImportPath] = p
	}
	l.external = importer.ForCompiler(l.files, "gc", func(path string) (io.ReadCloser, error) {
		if export := l.metadata[path].Export; export != "" {
			return os.Open(export)
		}
		return nil, fmt.Errorf("no cached export data for %s", path)
	})
	for path, meta := range l.metadata {
		// The synthetic test main has no selected file; a real package
		// with a .test suffix is still eligible in either pass.
		if !l.local(meta) {
			continue
		}
		want := len(input.Files) == 0
		for _, name := range meta.GoFiles {
			if relative, err := filepath.Rel(root, filepath.Join(meta.Dir, name)); err == nil && l.selected[relative] {
				want = true
				break
			}
		}
		if want {
			if _, err := l.load(path); err != nil {
				return fmt.Errorf("type check %s: %w", path, err)
			}
		}
	}
	for name := range l.selected {
		if _, ok := l.result.References[name]; !ok {
			l.result.Unresolved[name] = []string{"file not selected by Go build constraints"}
		}
	}
	return json.NewEncoder(os.Stdout).Encode(l.result)
}

func main() {
	if err := run(); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
