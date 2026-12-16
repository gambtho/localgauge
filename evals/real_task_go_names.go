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
	StructShape                string `json:",omitempty"`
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
	shapes   map[*types.TypeName]string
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
	info := &types.Info{
		Defs: map[*ast.Ident]types.Object{}, Uses: map[*ast.Ident]types.Object{},
		Types: map[ast.Expr]types.TypeAndValue{}, Instances: map[*ast.Ident]types.Instance{},
	}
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
					shape, err := structShape(l.files, spec)
					if err != nil {
						return nil, err
					}
					l.shapes[obj] = shape
					l.ownFields(obj.Name(), obj.Type().Underlying().(*types.Struct))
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
		unresolved := func(pos token.Pos, message string) {
			l.result.Unresolved[name] = append(l.result.Unresolved[name], fmt.Sprintf("%s: %s", l.files.Position(pos), message))
		}
		use := func(pos token.Pos, obj types.Object) {
			sym, ok := l.describe(obj)
			if ok && !seen[sym.Package+"."+sym.Name] {
				l.result.References[name] = append(l.result.References[name], sym)
				seen[sym.Package+"."+sym.Name] = true
			} else if !ok && l.unownedMember(obj) {
				unresolved(pos, "cannot check member "+obj.Name()+" without a declaration owner")
			} else if obj != nil && obj.Pkg() != nil && obj.Pkg().Path() == "reflect" {
				switch obj.Name() {
				case "FieldByName", "MethodByName", "FieldByNameFunc", "Method":
					unresolved(pos, "reflect."+obj.Name())
				}
			}
		}
		ast.Walk(implicitUses{info: info, use: use, unresolved: unresolved, directFmt: map[*ast.Ident]bool{}}, file)
		sort.Slice(l.result.References[name], func(i, j int) bool {
			a, b := l.result.References[name][i], l.result.References[name][j]
			return a.Package+"."+a.Name < b.Package+"."+b.Name
		})
	}
	return pkg, nil
}

// Follow inline structs, not named fields that are declared by another type.
func (l *loader) ownFields(owner string, s *types.Struct) {
	for field := range s.Fields() {
		l.owners[field] = owner
		if nested, ok := field.Type().(*types.Struct); ok {
			l.ownFields(owner+"."+field.Name(), nested)
		}
	}
}

// Struct tags describe data (for example JSON keys), not new names. Keep the
// full declaration as well; this shape is only for comparison of internal types.
func structShape(files *token.FileSet, spec *ast.TypeSpec) (string, error) {
	tags := map[*ast.Field]*ast.BasicLit{}
	ast.Inspect(spec.Type, func(node ast.Node) bool {
		if field, ok := node.(*ast.Field); ok && field.Tag != nil {
			tags[field] = field.Tag
			field.Tag = nil
		}
		return true
	})
	var syntax bytes.Buffer
	err := format.Node(&syntax, files, spec)
	for field, tag := range tags {
		field.Tag = tag
	}
	return syntax.String(), err
}

// go/types records source types but not all of their destination types. Walk
// the contexts that box values in interfaces, and look up each implementation
// method on the concrete type (including pointer and promoted methods).
type implicitUses struct {
	info       *types.Info
	results    *types.Tuple
	use        func(token.Pos, types.Object)
	unresolved func(token.Pos, string)
	directFmt  map[*ast.Ident]bool
}

func (v implicitUses) conversion(pos token.Pos, src, dst types.Type) {
	if src == nil || dst == nil || types.IsInterface(src) {
		return
	}
	if basic, ok := src.(*types.Basic); ok && basic.Kind() == types.UntypedNil {
		return // nil provides no implementation methods.
	}
	if iface, ok := dst.Underlying().(*types.Interface); ok {
		for method := range iface.Methods() {
			obj, _, _ := types.LookupFieldOrMethod(src, false, method.Pkg(), method.Name())
			if obj == nil {
				v.unresolved(pos, "cannot resolve interface method "+method.Name())
			} else {
				v.use(pos, obj)
			}
		}
	}
}

func (v implicitUses) assertion(pos token.Pos, src, asserted types.Type) {
	if asserted == nil || src == nil {
		return
	}
	if iface, ok := asserted.Underlying().(*types.Interface); ok {
		if !types.Implements(src, iface) {
			v.unresolved(pos, "cannot resolve interface assertion to "+types.TypeString(asserted, nil))
		}
		return
	}
	v.conversion(pos, asserted, src)
}

func (v implicitUses) convert(expr ast.Expr, dst types.Type) {
	v.conversion(expr.Pos(), v.info.TypeOf(expr), dst)
}

func (v implicitUses) values(exprs []ast.Expr, dst func(int) types.Type) {
	if len(exprs) == 1 {
		if tuple, ok := v.info.TypeOf(exprs[0]).(*types.Tuple); ok {
			for i := 0; i < tuple.Len(); i++ {
				v.conversion(exprs[0].Pos(), tuple.At(i).Type(), dst(i))
			}
			return
		}
	}
	for i, expr := range exprs {
		v.convert(expr, dst(i))
	}
}

func tupleType(tuple *types.Tuple, i int) types.Type {
	if i < tuple.Len() {
		return tuple.At(i).Type()
	}
	return nil
}

func (v implicitUses) call(n *ast.CallExpr) {
	fun := v.info.Types[n.Fun]
	if fun.IsType() && len(n.Args) == 1 {
		v.convert(n.Args[0], fun.Type)
		return
	}
	if fun.Type != nil {
		if sig, ok := fun.Type.Underlying().(*types.Signature); ok {
			params := sig.Params()
			v.values(n.Args, func(i int) types.Type {
				if sig.Variadic() && i >= params.Len()-1 && !n.Ellipsis.IsValid() {
					return params.At(params.Len() - 1).Type().(*types.Slice).Elem()
				}
				return tupleType(params, i)
			})
		}
	}
	fn := ast.Unparen(n.Fun)
	if sel, ok := fn.(*ast.SelectorExpr); ok {
		fn = sel.Sel
	}
	if id, ok := fn.(*ast.Ident); ok {
		if obj, first := formatFunction(v.info.Uses[id]); first >= 0 {
			v.directFmt[id] = true
			v.formatArgs(n, obj.Pkg(), first)
		}
	}
}

func formatFunction(obj types.Object) (*types.Func, int) {
	fn, ok := obj.(*types.Func)
	if !ok || fn.Pkg() == nil || fn.Pkg().Path() != "fmt" {
		return nil, -1
	}
	switch fn.Name() {
	case "Print", "Println", "Sprint", "Sprintln":
		return fn, 0
	case "Printf", "Sprintf", "Errorf", "Fprint", "Fprintln", "Append", "Appendln":
		return fn, 1
	case "Fprintf", "Appendf":
		return fn, 2
	}
	return nil, -1
}

func (v implicitUses) formatArgs(call *ast.CallExpr, pkg *types.Package, first int) {
	seen := map[types.Type]bool{}
	var inspect func(token.Pos, types.Type)
	inspect = func(pos token.Pos, t types.Type) {
		if t == nil || seen[t] {
			return
		}
		seen[t] = true
		if types.IsInterface(t) {
			v.unresolved(pos, "cannot resolve fmt dispatch on an interface value")
			return
		}
		// Formatting verbs and flags may come from runtime values. Count
		// each compatible hook rather than guessing which one runs.
		for _, name := range []string{"Formatter", "Stringer", "GoStringer"} {
			iface := pkg.Scope().Lookup(name).Type().Underlying().(*types.Interface)
			if types.Implements(t, iface) {
				v.conversion(pos, t, iface)
			}
		}
		errorType := types.Universe.Lookup("error").Type()
		if types.Implements(t, errorType.Underlying().(*types.Interface)) {
			v.conversion(pos, t, errorType)
		}
		switch u := t.Underlying().(type) {
		case *types.Pointer:
			switch u.Elem().Underlying().(type) {
			case *types.Array, *types.Slice, *types.Map, *types.Struct:
				inspect(pos, u.Elem())
			}
		case *types.Array:
			inspect(pos, u.Elem())
		case *types.Slice:
			inspect(pos, u.Elem())
		case *types.Map:
			inspect(pos, u.Key())
			inspect(pos, u.Elem())
		case *types.Struct:
			for field := range u.Fields() {
				if field.Exported() {
					inspect(pos, field.Type())
				}
			}
		}
	}
	for i, arg := range call.Args {
		if tuple, ok := v.info.TypeOf(arg).(*types.Tuple); ok {
			for j := first; j < tuple.Len(); j++ {
				inspect(arg.Pos(), tuple.At(j).Type())
			}
		} else if i >= first {
			inspect(arg.Pos(), v.info.TypeOf(arg))
		}
	}
}

func (v implicitUses) Visit(node ast.Node) ast.Visitor {
	switch n := node.(type) {
	case *ast.Ident:
		obj := v.info.Uses[n]
		v.use(n.Pos(), obj)
		if fn, first := formatFunction(obj); first >= 0 && !v.directFmt[n] {
			v.unresolved(n.Pos(), "cannot resolve indirect fmt."+fn.Name()+" dispatch")
		}
		if inst, ok := v.info.Instances[n]; ok {
			var params *types.TypeParamList
			switch t := obj.Type().(type) {
			case *types.Named:
				params = t.TypeParams()
			case *types.Alias:
				params = t.TypeParams()
			case *types.Signature:
				params = t.TypeParams()
			}
			for i := 0; i < params.Len(); i++ {
				v.conversion(n.Pos(), inst.TypeArgs.At(i), params.At(i).Constraint())
			}
		}
	case *ast.FuncDecl:
		v.results = v.info.Defs[n.Name].Type().(*types.Signature).Results()
	case *ast.FuncLit:
		v.results = v.info.TypeOf(n).(*types.Signature).Results()
	case *ast.AssignStmt:
		v.values(n.Rhs, func(i int) types.Type { return v.info.TypeOf(n.Lhs[i]) })
	case *ast.ValueSpec:
		v.values(n.Values, func(i int) types.Type { return v.info.Defs[n.Names[i]].Type() })
	case *ast.ReturnStmt:
		v.values(n.Results, func(i int) types.Type { return tupleType(v.results, i) })
	case *ast.CallExpr:
		v.call(n)
	case *ast.SendStmt:
		if ch, ok := v.info.TypeOf(n.Chan).Underlying().(*types.Chan); ok {
			v.convert(n.Value, ch.Elem())
		} else {
			v.unresolved(n.Pos(), "cannot resolve send on a type parameter")
		}
	case *ast.SwitchStmt:
		if n.Tag != nil {
			for _, clause := range n.Body.List {
				for _, expr := range clause.(*ast.CaseClause).List {
					v.convert(expr, v.info.TypeOf(n.Tag))
					v.convert(n.Tag, v.info.TypeOf(expr))
				}
			}
		}
	case *ast.TypeSwitchStmt:
		var expr ast.Expr
		switch assign := n.Assign.(type) {
		case *ast.ExprStmt:
			expr = assign.X
		case *ast.AssignStmt:
			expr = assign.Rhs[0]
		}
		if assertion, ok := ast.Unparen(expr).(*ast.TypeAssertExpr); ok {
			src := v.info.TypeOf(assertion.X)
			for _, clause := range n.Body.List {
				for _, t := range clause.(*ast.CaseClause).List {
					v.assertion(t.Pos(), src, v.info.TypeOf(t))
				}
			}
		}
	case *ast.IndexExpr:
		if t := v.info.TypeOf(n.X); t != nil {
			if m, ok := t.Underlying().(*types.Map); ok {
				v.convert(n.Index, m.Key())
			}
		}
	case *ast.BinaryExpr:
		if n.Op == token.EQL || n.Op == token.NEQ {
			v.convert(n.X, v.info.TypeOf(n.Y))
			v.convert(n.Y, v.info.TypeOf(n.X))
		}
	case *ast.TypeAssertExpr:
		if n.Type != nil {
			v.assertion(n.Pos(), v.info.TypeOf(n.X), v.info.TypeOf(n.Type))
		}
	case *ast.CompositeLit:
		t := v.info.TypeOf(n)
		if ptr, ok := t.(*types.Pointer); ok {
			t = ptr.Elem()
		}
		for i, item := range n.Elts {
			keyed, hasKey := item.(*ast.KeyValueExpr)
			if hasKey {
				item = keyed.Value
			}
			switch u := t.Underlying().(type) {
			case *types.Array:
				v.convert(item, u.Elem())
			case *types.Slice:
				v.convert(item, u.Elem())
			case *types.Map:
				v.convert(keyed.Key, u.Key())
				v.convert(item, u.Elem())
			case *types.Struct:
				if hasKey {
					v.convert(item, v.info.TypeOf(keyed.Key))
				} else {
					v.convert(item, u.Field(i).Type())
				}
			}
		}
	}
	return v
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
		for _, component := range strings.Split(owner, ".") {
			public = public && ast.IsExported(component)
		}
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
	typeName, _ := obj.(*types.TypeName)
	return symbol{pkg, name, declaration, public, l.shapes[typeName]}, true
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
	l := loader{root: root, files: token.NewFileSet(), metadata: map[string]listedPackage{}, packages: map[string]*types.Package{}, owners: map[types.Object]string{}, typeDecl: map[*types.TypeName]string{}, shapes: map[*types.TypeName]string{}, result: report{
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
