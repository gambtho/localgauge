# Real-world coding tasks

This corpus contains pinned, public-repository tasks across eight coding categories. It is model-agnostic: later Pi, hosted-model, and hybrid runs can consume the same `task.json` manifest and acceptance rules. Validation here never runs a model and never contacts an inference server.

## Validate offline

Prefetch once into a caller-owned scratch directory, then repeat from cache:

```bash
python3 -m evals.validate_real_tasks --cache-dir /path/to/scratch
python3 -m evals.validate_real_tasks --cache-dir /path/to/scratch --cache-only
```

When changing a task, also run `python3 -m evals.validate_real_tasks --cache-dir /path/to/scratch --cache-only --check-solver-feedback`. This runs the advertised commands on fresh copies of the reference and any equivalent variants without hidden files. Start, reference, variant, and feedback phases each get a fresh writable sandbox home. Tasks with an explicit solver command list get this check by default; the flag includes older manifests too. A nonzero exit means a reference, expected failure, variant, or solver check did not behave as declared. Use `--task <slug>` to validate one task. The manifests use the pinned public source URL by default; set `LOCALGAUGE_REAL_TASK_SOURCE_URL` to override it when needed. The first command fetches the pinned source and Go modules into the scratch directory. The second performs no source or dependency fetch and runs start/reference verification in network-isolated bwrap sandboxes. The validator removes per-run workspaces after recording its JSON evidence; source and module caches remain caller-owned scratch data.

Offline validation needs Git, Python 3, Go 1.26 or newer for the pinned SlabLedger modules, and bwrap. Put the required Go installation on `PATH` for both prefetch and cache-only validation. The sandbox sets `GOTOOLCHAIN=local`, so a cached or auto-downloaded newer toolchain does not replace the installation on `PATH`. With an older Go, the behavioral command can exit 1 before running any tests. Pi and Node are needed only for a model attempt. No dependency is installed system-wide.

To run the corpus integration gate with `python3 -m unittest`, point it at a pre-fetched cache:

```bash
MODEL_REAL_TASK_CACHE=/path/to/scratch python3 -m unittest discover
```

Without that variable, the prefetched corpus gate is skipped while manifest, patch, sandbox, and runner unit tests still run.

For candidate preflight, run both checks against the same cache (repeat `--task` for multiple slugs):

```bash
python3 -m evals.check_real_task_names --cache-dir /path/to/scratch --task <slug>
python3 -m evals.check_real_task_context --cache-dir /path/to/scratch --task <slug>
```

The name check compares project references in hidden Go or Python test files against the pinned source. A new public name must have its declaration in `TASK.md` as code; a new internal name or an unresolved reference fails the check. The context check calls the hosted collector on the prepared start without making a model request. Neither check replaces start/reference verification.

## Manifest contract

Each task directory contains:

- `task.json` — schema version, category, prompt filename, pinned public source, runtime commands, allowed/protected paths, patch filenames, and category acceptance.
- `TASK.md` — the model-visible instruction.
- `setup.patch` — optional host-applied patch that creates the intended starting state, such as removing a reference test or planting a review defect.
- `hidden.patch` — tests or structural checks applied only to host-owned verification copies.
- `reference.patch` — the host-owned reference solution or structured submission.
- `mutant.patch` — required only for test-generation tasks; submitted tests must pass correct code and fail this mutant.
- Variant patches — optional host-only regression fixtures, applied *after* the reference. In `validation_variants`, map a patch label to `[]` for an equivalent solution, or to the exact verifier failure criteria for a wrong solution. The offline validator does not support combining variants with a `recovery_command`.

`runtime.commands` are host verifier commands. `runtime.solver_commands` lists the commands the solver can run without hidden files, including commands advertised in `TASK.md`. If omitted it defaults to the first runtime command for compatibility with existing tasks. Use an empty list when there is no solver check. Keep the prompt and the list in sync when adding or changing a command. A recovery probe that intentionally fails once is declared separately by `acceptance.recovery_command`.

The model workspace is exported with `git archive` and receives a fresh local baseline. Upstream Git objects, task patches, and the source cache are not mounted into its sandbox. `allowed` controls submission scope; `protected` paths must remain byte-identical. Results include `unnecessary_changes` and `unnecessary_line_count` relative to the reference patch so later runs can count, but not blindly penalize, extra work.

All runtime commands use a bounded 60-second timeout, `GOPROXY=off`, a read-only module cache, and `bwrap --unshare-net`. The sandbox test first proves a host loopback listener is reachable outside bwrap, then proves the same connection is denied inside the verification namespace.

## Category acceptance

- **Small bug fix / multi-file feature / plan following:** the pinned start fails the intended hidden behavior or plan-step command; the reference patch passes. Protected and scope checks always apply.
- **Unit test generation:** submitted tests pass the corrected code and fail every declared mutant, so partial tests cannot omit populated, zero-value, or encoded-string contract checks.
- **CI diagnosis:** an injected checker distinguishes the broken filter pattern from the corrected workflow.
- **Code review:** the model writes `review.json` as `{"schema_version":1,"findings":[{"id":"...","path":"...","line":1,"why":"..."}]}`. Acceptance matches known defect path and line with zero unrecognized locations; the model chooses any non-secret finding ID. No implementation diff is required.
- **Refactor:** all behavior tests pass and a named structural checker proves the requested consolidation or unit naming.
- **Tool-call recovery:** a task-local command exits nonzero on its first invocation in the attempt state and succeeds on the same invocation rerun. Acceptance requires correlated Pi tool events showing failure followed by success, then checks the actual migration fix.

## Sources and attribution

Each task records the public source URL and exact start and reference SHAs. Some tasks also support an environment override for the source URL.

### SlabLedger

The original ten tasks use [SlabLedger](https://github.com/guarzo/slabledger) (MIT):

| Slug | Category | Reference commit |
|---|---|---|
| `bugfix-intelligence-json` | small bug fix | `7f7e6bf0d8219e376490c75f54d268330f4cfe5a` |
| `bugfix-dhlisting-json` | small bug fix | `5677cbdafbc6f7e172809d7841e7e75155715a89` |
| `testgen-intelligence-json` | unit test generation | `7f7e6bf0d8219e376490c75f54d268330f4cfe5a` |
| `ci-paths-filter` | diagnose failing CI | `40ffae0b54eeca359a4b3ad8b97298b35aa604fb` |
| `feature-config-default-port` | multi-file feature | `9ba0643d5cefb517e2650247a966ae8928a1f5c8` |
| `review-config-default-port` | code review | `9ba0643d5cefb517e2650247a966ae8928a1f5c8` |
| `refactor-sell-sheet-cents` | behavior-preserving refactor | `f0890907bfd407d81ce7eeb4d7ee08d4768753d5` |
| `refactor-shared-helpers` | behavior-preserving refactor | `c0c7d9a90475468905f7e3e4d3806d5847204988` |
| `recover-migration-index` | tool-call recovery | `661d10ebd8c51e96f02ed54a1156583b1d028193` |
| `plan-dh-cert-resolution` | plan following | `b40431dc0f3ecf13fa4234723a4f1ea4fd6b769f` |

### Real candidates 2

The [real-candidates-2](../real-candidates-2.json) set contains uncalibrated Go and Python tasks. Upstream license texts are included with each task.

| Slug | Source | License | Start commit | Reference commit |
|---|---|---|---|---|
| `click-runner-context` | [Click](https://github.com/pallets/click) | BSD-3-Clause | `dd149eb3129d887a22202c3fafa5ceb0e0d7018d` | `fdb65f4809719580436acb067410cec64433e5de` |
| `logr-empty-keys` | [logr](https://github.com/go-logr/logr) | Apache-2.0 | `f2bf57a84cd9c13baa55042bca6f4d75b8ffc79e` | `a18bb2c3f026ce20a42216d7640071e4a2ad99c2` |
| `packaging-syntax-details` | [packaging](https://github.com/pypa/packaging) | Apache-2.0 OR BSD-2-Clause | `46167dcdb1c8ae42c2dd72d3fdb91564be65a0db` | `0efe21aa398df645c259ee31e54a8a4400b1fc6b` |
| `pflag-numeric-errors` | [pflag](https://github.com/spf13/pflag) | BSD-3-Clause | `d77ebfaebd65f3d860d1351b6b4b01827e54e8e5` | `eef4aa0ccde11adacf2490d59c640d11c3fff432` |
| `toml-local-times` | [BurntSushi/toml](https://github.com/BurntSushi/toml) | MIT | `277ecb0abd5e5945cf4c0a5cf3668759a27aa7fd` | `c6d720d83547bb8d7afb067ba9df8bad0323e2d1` |

### Real candidates 3

The [real-candidates-3](../real-candidates-3.json) set is uncalibrated. Each task checks a case that an initial upstream change missed. The reference patches isolate the relevant production changes and may include local corrections for cases covered by the task. Upstream license texts are included with each task.

| Slug | Source | License | Start commit | Initial change | Reference commit |
|---|---|---|---|---|---|
| `goccy-nested-aliases` | [goccy/go-yaml](https://github.com/goccy/go-yaml) | MIT | `b0ab06985557a2d84913ecba6dda0dbedbd5e154` | [92bc79c](https://github.com/goccy/go-yaml/commit/92bc79cb5f685e999ad131473168fc45215d12d9) | [18d36e3](https://github.com/goccy/go-yaml/commit/18d36e38e365d3f63b4fe33a6612d1520c1b99da) |
| `goqu-custom-join` | [goqu](https://github.com/doug-martin/goqu) | MIT | `7172d6ec59cc93a9edea9d345fed6bb01f1958d5` | [95f448a](https://github.com/doug-martin/goqu/commit/95f448a35acdd5b617d5998f5d112d9231ec312a) | [4af4b2c](https://github.com/doug-martin/goqu/commit/4af4b2c6b4d3850a19cc4304107e4613760daaea) |
| `pyparsing-repeated-expressions` | [pyparsing](https://github.com/pyparsing/pyparsing) | MIT | `77c50a89cd0b91005b570a1c926900f484ca4421` | [d067348](https://github.com/pyparsing/pyparsing/commit/d0673488e389b36989f495d5006b78f0b9ff9527) | [efd56db](https://github.com/pyparsing/pyparsing/commit/efd56db4e59f36b1673ce0eb0823e3afaa9d1201) |
| `rich-grapheme-spans` | [Rich](https://github.com/Textualize/rich) | MIT | `27701029082052c6541031b6f139097230253900` | [60b064a7](https://github.com/Textualize/rich/commit/60b064a70a9db813e96955b7b344f61f62817f4c) | [7338cb9d](https://github.com/Textualize/rich/commit/7338cb9dafd0d0e916585f191ae505b3e602bb51) |
| `urfave-required-arguments` | [urfave/cli](https://github.com/urfave/cli) | MIT | `4c19740af571db4fa063de81c7ab0e56c5085fa2` | [11b3f89](https://github.com/urfave/cli/commit/11b3f894480106cf4f3e34f01078286912e30b72) | [7187b7d](https://github.com/urfave/cli/commit/7187b7dcbdc7b6960fe7a03fa3dd84e93401ede8) |
| `yaml-tab-indentation` | [yaml/go-yaml](https://github.com/yaml/go-yaml) | Apache-2.0 | `63b7f55ac9e2fe9e683597b655cc955419065fbb` | [01b5d01](https://github.com/yaml/go-yaml/commit/01b5d012158d40951bfcb78fdf8c42cef7a75934) | [b25eca5](https://github.com/yaml/go-yaml/commit/b25eca510069425553bfde10c7e93eb089d91367) |

### Real candidates 4

The [real-candidates-4](../real-candidates-4.json) set is uncalibrated. Like real-candidates-3, each task checks a case that an initial upstream change missed, and the reference patches isolate the relevant production changes and may include local corrections for cases covered by the task. These tasks also aim at harder shapes: solutions of a few hundred lines, start states that never finish on some inputs (their checks run each case under a timeout), and changes across several files where every allowed file is named in `TASK.md`. Some setup patches add support files that the start commit lacks, such as module files or a small stand-in for a third-party package. Upstream license texts are included with each task.

| Slug | Source | License | Start commit | Initial change | Reference commit |
|---|---|---|---|---|---|
| `attrs-field-aliases` | [attrs](https://github.com/python-attrs/attrs) | MIT | `69aca6c130d98dacc31888607fa62fd28004cc2b` | [ee3ecb1](https://github.com/python-attrs/attrs/commit/ee3ecb112f6af7f131a518058b2d0a7793edaa06) | [862696a](https://github.com/python-attrs/attrs/commit/862696afb52fb7c0d47d45e05ec4feb844c11001) |
| `cast-unsigned-integers` | [spf13/cast](https://github.com/spf13/cast) | MIT | `df9611b94225ae6caad3f237aea7da77030bf780` | [d37435d](https://github.com/spf13/cast/commit/d37435d953027c4d1aeb312dda6f8f2fac6f5cb0) | [758cd85](https://github.com/spf13/cast/commit/758cd85768ec9302c050162a9c216cdccac57975) |
| `dateutil-iso-week-dates` | [dateutil](https://github.com/dateutil/dateutil) | Apache-2.0 AND BSD-3-Clause | `84623e05febb90063fdabcc8551be4e389429fa3` | [eccd215](https://github.com/dateutil/dateutil/commit/eccd2151f82ae27fad7e5181f0920a056cb36616) | [9a135d0](https://github.com/dateutil/dateutil/commit/9a135d017792b9f5ff87a0f916dc5eb65f51ec47) |
| `gin-toml-format` | [gin](https://github.com/gin-gonic/gin) | MIT | `4ccfa7c275c449990818e46759d5974a953cc1c1` | [ed03102](https://github.com/gin-gonic/gin/commit/ed03102ef0b08c552bc3d0a73fbd98307461abcc) | [e737e3e](https://github.com/gin-gonic/gin/commit/e737e3e267beb4dc3bab16cc8be59e3902d98a94) |
| `gomarkdown-unclosed-fence-term` | [gomarkdown/markdown](https://github.com/gomarkdown/markdown) | BSD-2-Clause | `d03b89096d81f76f26579c2efeb0da0a74192d94` | [87d094f](https://github.com/gomarkdown/markdown/commit/87d094f40b923457c5c827310f2a8b10e819b6dc) | [865e83d](https://github.com/gomarkdown/markdown/commit/865e83d2b7c99cc39ddbf36bf59a671141b74446) |
| `markdown-unclosed-comments` | [Python-Markdown](https://github.com/Python-Markdown/markdown) | BSD-3-Clause | `89112c293f7b399ae8808f3a06306f46601e9684` | [fb6b27a](https://github.com/Python-Markdown/markdown/commit/fb6b27a6ff90980b5bcb0cd51528a7c9dc3a93ca) | [f925349](https://github.com/Python-Markdown/markdown/commit/f9253495f5d9919f2fdd5e147832b5fc21330f65) |
| `match-wildcard-escapes` | [tidwall/match](https://github.com/tidwall/match) | MIT | `82db0acde16ee8fbfea7a1720b9d788794eeaa1b` | [c2f5341](https://github.com/tidwall/match/commit/c2f534168b739a7ec1821a33839fb2f029f26bbc) | [84b6aac](https://github.com/tidwall/match/commit/84b6aacbb9b34cf59900d47c7209e251dcd020b2) |
| `pygments-tablegen-lexer` | [Pygments](https://github.com/pygments/pygments) | BSD-2-Clause | `ce9354d2520f8bfe9b31e6c8687eb331ef1e44cd` | [0fd3bb18](https://github.com/pygments/pygments/commit/0fd3bb18a7b5612b3737253d74c470394b6c39ef) | [96fff34d](https://github.com/pygments/pygments/commit/96fff34d1196f95e556ba41a6eb90f358bd9916f) |

### Recent multi-file changes

The `hard-candidates-1` set contains candidates from recent multi-file changes. `bubbletea-drain-terminal-replies` and `bubbletea-program-status` are listed for attribution but excluded from the set: their hidden checks require new internal or undocumented names.

| Task | Repository | License | Upstream PR | Start | Merge |
|---|---|---|---|---|---|
| `anyio-async-portal-call` | [agronholm/anyio](https://github.com/agronholm/anyio) | MIT | [PR 1343](https://github.com/agronholm/anyio/pull/1343) | `1af29a44a9d9f3d76817668430ff7eb8df00257b` | `02ff4f85650413b1c4d12aeafa0a4f9290766393` |
| `anyio-send-socket-descriptors` | [agronholm/anyio](https://github.com/agronholm/anyio) | MIT | [PR 1510](https://github.com/agronholm/anyio/pull/1510) | `98060bb2ad6ac29e99e09aa8aef365c5910f508c` | `be2782554efcf1f87e0a1e2e937606a9052d988f` |
| `anyio-token-schedule` | [agronholm/anyio](https://github.com/agronholm/anyio) | MIT | [PR 1493](https://github.com/agronholm/anyio/pull/1493) | `72d189fa1d6f35702194d56632e7dfd3e406bc17` | `61d16c1251989e1f4bddbba0721425781bed3c0b` |
| `babel-po-concat-context` | [python-babel/babel](https://github.com/python-babel/babel) | BSD-3-Clause | [PR 1316](https://github.com/python-babel/babel/pull/1316) | `1a0763a98d706d9c140c2b91056e256f4427464c` | `b75ad04c265467bba93b3347a0ca21218f4bdd6c` |
| `babel-zoneinfo-default` | [python-babel/babel](https://github.com/python-babel/babel) | BSD-3-Clause | [PR 1472](https://github.com/python-babel/babel/pull/1472) | `b778b94e19ddda2d63717855e368ccf3127c6b5d` | `394f91a41e5e9582e4a61502be8269fe6bebb676` |
| `bubbletea-cap-redundant-flushes` | [charmbracelet/bubbletea](https://github.com/charmbracelet/bubbletea) | MIT | [PR 1921](https://github.com/charmbracelet/bubbletea/pull/1921) | `a74cd2eaeb9c878bf90ec4d8ba147eb50980e08c` | `18bc705d78e7d550313d65f3b24e2afb14940467` |
| `bubbletea-drain-terminal-replies` | [charmbracelet/bubbletea](https://github.com/charmbracelet/bubbletea) | MIT | [PR 1894](https://github.com/charmbracelet/bubbletea/pull/1894) | `b681f235592084b01a4cb2d21847a767970627b8` | `585149e50e7c3f1002db5d0fc3912c44bbc6ef92` |
| `bubbletea-program-resume` | [charmbracelet/bubbletea](https://github.com/charmbracelet/bubbletea) | MIT | [PR 1908](https://github.com/charmbracelet/bubbletea/pull/1908) | `4d611720dd2bb4036932f29519d519fb4ce8af41` | `bb45cb61b7642babc469c8e21950d2a0ec1e11a2` |
| `bubbletea-program-status` | [charmbracelet/bubbletea](https://github.com/charmbracelet/bubbletea) | MIT | [PR 1841](https://github.com/charmbracelet/bubbletea/pull/1841) | `96d69d2f7eb182bb311be08fc56ed2c208239aff` | `41bc6265643a4709ad355581b01e6bb70b2ed8ea` |
| `bubbletea-subprocess-view` | [charmbracelet/bubbletea](https://github.com/charmbracelet/bubbletea) | MIT | [PR 1762](https://github.com/charmbracelet/bubbletea/pull/1762) | `7a446b73f6f1cae03a91160e97e040bce334beba` | `9806b0c763fb391cc2c4ffbb3aa243b901a812ef` |
| `go-git-fetch-have-order` | [go-git/go-git](https://github.com/go-git/go-git) | Apache-2.0 | [PR 2704](https://github.com/go-git/go-git/pull/2704) | `db299f22b08d36c9987b472898807bdfdb79892f` | `cde77b533bbd1a0c1469c9c79ac3ecdc1f2a1362` |
| `go-git-short-fetch-response` | [go-git/go-git](https://github.com/go-git/go-git) | Apache-2.0 | [PR 2702](https://github.com/go-git/go-git/pull/2702) | `888f972252dd98ce5170fdb9692235f03c08d4c0` | `db299f22b08d36c9987b472898807bdfdb79892f` |
| `isort-semicolon-directives` | [PyCQA/isort](https://github.com/PyCQA/isort) | MIT | [PR 2674](https://github.com/PyCQA/isort/pull/2674) | `2acb491e283dd1c60c4390ce75901d034c21fb2e` | `5741a9b3959fa0af8d1757549b5b08cc2549a3cf` |
| `lipgloss-32bit-style-flags` | [charmbracelet/lipgloss](https://github.com/charmbracelet/lipgloss) | MIT | [PR 732](https://github.com/charmbracelet/lipgloss/pull/732) | `8c6bfaf911d11836048d527855931cb00c067013` | `4b8c6673522d1d85b575676ce8e2dcd0d4f5e818` |
| `pip-local-lock-groups` | [pypa/pip](https://github.com/pypa/pip) | MIT | [PR 14390](https://github.com/pypa/pip/pull/14390) | `13ae467a54692bd0c16f8aa5029b5c5cccf4e331` | `08420b4263d3a095fd291a3fdaeca5c3ae602155` |
| `pip-marker-free-resolution-errors` | [pypa/pip](https://github.com/pypa/pip) | MIT | [PR 13659](https://github.com/pypa/pip/pull/13659) | `7b566d160ddb07cb98eef3e306c9e93b0ae8d3d5` | `c116a5dac5935bb51f32b46842e93b8f13e72604` |
| `pip-reject-extra-arguments` | [pypa/pip](https://github.com/pypa/pip) | MIT | [PR 14391](https://github.com/pypa/pip/pull/14391) | `a4a111d0642fc9a46e0e4bddbe929ac731c734e6` | `4b71f36fb4dfbc87ce65ac4710eeccf81d379f55` |
| `pip-wheel-install-import-guard` | [pypa/pip](https://github.com/pypa/pip) | MIT | [PR 14247](https://github.com/pypa/pip/pull/14247) | `bde926f7c46bf9946f05775c320b9843c855c26b` | `8e3414c2255324ad806fe83931009ea1b8dc4db9` |
| `prometheus-integer-byte-buckets` | [prometheus/client_golang](https://github.com/prometheus/client_golang) | Apache-2.0 | [PR 2230](https://github.com/prometheus/client_golang/pull/2230) | `74728a8470948ad7f381bbb61689f9e983313525` | `6a548be375501935037d5dcae68f980710f5ec5e` |
| `yq-inplace-symlink` | [mikefarah/yq](https://github.com/mikefarah/yq) | MIT | [PR 2973](https://github.com/mikefarah/yq/pull/2973) | `b8093232caa4be5c005790f6b6915d0d8f617236` | `f48f1de1f14e8cebf113c03a1e7f8001c939766a` |

The AnyIO fixtures include the Python module and PSF license from [typing-extensions 4.16.0](https://pypi.org/project/typing-extensions/4.16.0/). The isort fixture includes the Python module and MIT license from [mypy-extensions 1.1.0](https://pypi.org/project/mypy-extensions/1.1.0/). These dependencies are staged by the setup patches; the offline verifier does not install them.

### Larger multi-package changes

The `hard-candidates-2` set contains uncalibrated candidates from larger recent multi-package public changes; difficulty has not been measured.

| Task | Repository | License | Upstream PR | Start | Merge |
|---|---|---|---|---|---|
| `fasthttp-controller-deadlines` | [valyala/fasthttp](https://github.com/valyala/fasthttp) | MIT | [PR 2452](https://github.com/valyala/fasthttp/pull/2452) | `b6793996d7977b7eb8cdea17185c3b851bbb6eda` | `387671815eb331b38578a7ab0521e6342391ea4f` |
| `fasthttp-response-trailers` | [valyala/fasthttp](https://github.com/valyala/fasthttp) | MIT | [PR 2445](https://github.com/valyala/fasthttp/pull/2445) | `afb24bec5637e4cafbd5069e88ee00b11fd25961` | `8d27d4fe4b778c39504aabaf05214d772f8aa508` |
| `fiber-deprecation-headers` | [gofiber/fiber](https://github.com/gofiber/fiber) | MIT | [PR 4858](https://github.com/gofiber/fiber/pull/4858) | `bd011a0483985a972d2e08bfef7c1946a49747f1` | `376a017ff44d8497020e1a06dc973d457fe47fa8` |
| `mctop-lint-tool-schemas` | [aloki-alok/mctop](https://github.com/aloki-alok/mctop) | MIT | [PR 75](https://github.com/aloki-alok/mctop/pull/75) | `dc2882d1b2a1bef1f9a45a105c109f32a3698bc1` | `c951ce74e0a9d473e38e05a709b09a77dbfe6c83` |
| `werkzeug-cookie-environment` | [pallets/werkzeug](https://github.com/pallets/werkzeug) | BSD-3-Clause | [PR 3337](https://github.com/pallets/werkzeug/pull/3337) | `242a7380abcc325c7f0bc8f44eaf51377d6b5d8f` | `ec95ee993a7975460c2e6468ebeccdd7c67386ba` |
| `werkzeug-http-exception-responses` | [pallets/werkzeug](https://github.com/pallets/werkzeug) | BSD-3-Clause | [PR 3333](https://github.com/pallets/werkzeug/pull/3333) | `ce52388246d936600a0de36de221eb4e2b8bf232` | `665e760ca6325a348ce03e5cf780b17e4be01848` |

The Werkzeug fixtures stage the pure-Python files and BSD license from [MarkupSafe 3.0.4](https://pypi.org/project/MarkupSafe/3.0.4/).

### Long pilot tasks

The `long-pilot-1` set contains uncalibrated long tasks from recent multi-package public features; difficulty has not been measured.

| Task | Repository | License | Upstream PR | Start | Merge |
|---|---|---|---|---|---|
| `lazygit-commit-message-overlay` | [jesseduffield/lazygit](https://github.com/jesseduffield/lazygit) | MIT | [PR 6332](https://github.com/jesseduffield/lazygit/pull/6332) | `aa9d893321abbbbd5ef1d99ed748b4d42c3345ad` | `fe2993991a0f98e13cddf3c07fa8c1a5a3341bf0` |
| `opa-lucene-solr-filters` | [open-policy-agent/opa](https://github.com/open-policy-agent/opa) | Apache-2.0 | [PR 9376](https://github.com/open-policy-agent/opa/pull/9376) | `9a7cfff0d7f8a86d36289bf2585110322f103d5f` | `d284c26d2736a9132a3daeea06e9167712b7ccf6` |
| `protobom-cyclonedx-license-roundtrip` | [protobom/protobom](https://github.com/protobom/protobom) | Apache-2.0 | [PR 496](https://github.com/protobom/protobom/pull/496) | `eee1cd9d123e469f29f1a92bff93bb76c6cfef0f` | `17f0b446bf961f7f0792c7008fa00373c3f97980` |

The Protobom fixture supplies the identifier and deprecation fields from [SPDX License List 3.29.0](https://github.com/spdx/license-list-data/tree/v3.29.0) as offline input data. It does not include license texts.

### Short-ticket variants

The [terse-1](../terse-1.json) set pairs each `-terse` task with the source task of the same name without the suffix. It uses the same pinned commits, fixtures, tests, and licenses. The ticket excerpts are trimmed from these upstream issues or pull request descriptions:

| Source task | Ticket text |
|---|---|
| `anyio-async-portal-call` | [AnyIO issue 1342](https://github.com/agronholm/anyio/issues/1342) |
| `anyio-send-socket-descriptors` | [AnyIO PR 1510](https://github.com/agronholm/anyio/pull/1510) |
| `anyio-token-schedule` | [AnyIO PR 1493](https://github.com/agronholm/anyio/pull/1493) |
| `babel-zoneinfo-default` | [Babel PR 1472](https://github.com/python-babel/babel/pull/1472) |
| `bubbletea-cap-redundant-flushes` | [Bubble Tea issue 1857](https://github.com/charmbracelet/bubbletea/issues/1857) |
| `bubbletea-subprocess-view` | [Bubble Tea issue 431](https://github.com/charmbracelet/bubbletea/issues/431) |
| `lazygit-commit-message-overlay` | [Lazygit PR 6332](https://github.com/jesseduffield/lazygit/pull/6332) |
| `lipgloss-32bit-style-flags` | [Lip Gloss issue 731](https://github.com/charmbracelet/lipgloss/issues/731) |
| `pip-local-lock-groups` | [pip PR 14390](https://github.com/pypa/pip/pull/14390) |
| `protobom-cyclonedx-license-roundtrip` | [Protobom PR 496](https://github.com/protobom/protobom/pull/496) |
| `werkzeug-http-exception-responses` | [Werkzeug issue 3281](https://github.com/pallets/werkzeug/issues/3281) |
