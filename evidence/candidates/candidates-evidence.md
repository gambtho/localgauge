# Candidate task review evidence

This snapshot accompanies [issue #98](https://github.com/gambtho/localgauge/issues/98) and [PR #100](https://github.com/gambtho/localgauge/pull/100). It contains the sixteen held-back [task folders](evals/tasks/real) and four original candidate manifests: [hard-candidates-1](evals/tasks/hard-candidates-1.json), [hard-candidates-2](evals/tasks/hard-candidates-2.json), [long-pilot-1](evals/tasks/long-pilot-1.json), and [terse-1](evals/tasks/terse-1.json). They sit outside the runnable corpus. The manifests are unchanged membership records, not runnable sets here: they also list tasks not copied into this snapshot. The seven PR #100 fixtures are not duplicated.

## Method

A, B, and C label the same three hosted coding models throughout. Each row reports slots from one run. The three-attempt baseline planned three slots per model per task; the earlier screens and pilot had fewer. Counts are from the attempt ledgers, not from partial-credit scores. The offline verifier judged each submitted change after applying the hidden patch. The solver never received the hidden tests or their output. Pass means the original verifier accepted the change, not that an individual test passed. Build failures judged against the submission and baseline submissions rejected for binary changes count as judged failures. Infra means a slot started but received no correctness judgment (for example, a connection or protocol error, a privacy stop, or a verifier timeout). Unrun slots never started. The three-attempt baseline counts the final outcome once when a slot was retried.

The last column covers judged failures by attempt number. It lists top-level Go tests, not their nested subtests, or the standalone Python verifier as a single test. Names come from verifier output or, where all cases in a fully observed suite failed, from the fixture and the recorded case totals. A build failure can leave some test packages untested. Empty entries do not imply that all tests passed:

- Screen 1: all judged `bubbletea-program-resume` and `go-git-fetch-have-order` attempts failed to build one or more test packages but recorded no named test failure. The same applies to model A's `go-git-short-fetch-response` attempt 1.
- Long-task pilot: `opa-lucene-solr-filters` attempts A1 and C1 failed; the available ledger and regrade preserve outcomes and totals but not a list of failed test names.
- Three-attempt baseline: model A's `anyio-async-portal-call` attempt 2 and `anyio-async-portal-call-terse` attempt 1 were rejected for a binary change before verification.

Screen 1 ran earlier versions of `bubbletea-program-resume`, `go-git-fetch-have-order`, and `go-git-short-fetch-response`. Their task text changed before the snapshot; the first two also changed hidden checks. Do not read those rows as scores on the copied versions. In the three-attempt baseline, all judged attempts on the seven name-check holdbacks passed; some slots were unrun. The full-length Werkzeug tasks passed their judged screen 2 attempts; their findings below concern unstated contracts, not observed failures in that screen. The Protobom test names identify combined tests, not the specific assertions that failed.

## Issue #98: Contract gaps

| Task | Requirement not stated in the task text |
| --- | --- |
| [`go-git-fetch-have-order`](evals/tasks/real/go-git-fetch-have-order/TASK.md) | A round callback that changes the filter must produce an error containing `changed the filter`, return a nil pack reader, and close any returned body without reading it; the prompt only requires errors for unsupported filters. |
| [`go-git-short-fetch-response`](evals/tasks/real/go-git-short-fetch-response/TASK.md) | A sectionless flush or response-end must be rejected as malformed even though the visible examples accept an empty flush response. The exact date/ref argument order is also unstated. |
| [`isort-semicolon-directives`](evals/tasks/real/isort-semicolon-directives/TASK.md) | A trailing `isort: skip` must suppress discovery across the whole physical line, not just on the last statement to which the prompt attaches the comment. |
| [`opa-lucene-solr-filters`](evals/tasks/real/opa-lucene-solr-filters/TASK.md) | Exact diagnostics and HTTP error bodies are required even where the prompt specifies only what to reject. |
| [`bubbletea-program-resume`](evals/tasks/real/bubbletea-program-resume/TASK.md) | The tests need the changed full `View` declaration; the prompt does not give it. |
| [`werkzeug-cookie-environment`](evals/tasks/real/werkzeug-cookie-environment/TASK.md) | The tests need the changed `parse_cookie` signature; the prompt does not give it. |
| [`werkzeug-http-exception-responses`](evals/tasks/real/werkzeug-http-exception-responses/TASK.md) | The tests rely on contracts for `HTTPException`, `get_response` and `Unauthorized` that the prompt does not state. |
| [`werkzeug-http-exception-responses-terse`](evals/tasks/real/werkzeug-http-exception-responses-terse/TASK.md) | The tests rely on contracts for `HTTPException`, `get_response` and `Unauthorized` that the prompt does not state. |
| [`protobom-cyclonedx-license-roundtrip-terse`](evals/tasks/real/protobom-cyclonedx-license-roundtrip-terse/TASK.md) | The terse prompt does not say to replace `/` with `-` in both the minted license suffix and the name written back. |

| Task | Run | Model | Judged | Passes | Infra | Unrun | Failing hidden tests by attempt |
| --- | --- | --- | ---: | ---: | ---: | ---: | --- |
| `go-git-fetch-have-order` | screen 1 | A | 1 | 0 | 0 | 0 |  |
| `go-git-fetch-have-order` | screen 1 | B | 2 | 0 | 0 | 0 |  |
| `go-git-fetch-have-order` | screen 1 | C | 1 | 0 | 0 | 0 |  |
| `go-git-fetch-have-order` | screen 2 | A | 0 | 0 | 0 | 1 |  |
| `go-git-fetch-have-order` | screen 2 | B | 0 | 0 | 0 | 2 |  |
| `go-git-fetch-have-order` | screen 2 | C | 0 | 0 | 0 | 1 |  |
| `go-git-fetch-have-order` | baseline | A | 3 | 0 | 0 | 0 | 1: `TestNegotiateV2RejectsFilterSetByRound`; 2: `TestNegotiateV2RejectsFilterSetByRound`; 3: `TestNegotiateV2RejectsFilterSetByRound` |
| `go-git-fetch-have-order` | baseline | B | 2 | 0 | 0 | 1 | 1: `TestNegotiateV2RejectsFilterSetByRound`; 2: `TestNegotiateV2RejectsFilterSetByRound` |
| `go-git-fetch-have-order` | baseline | C | 3 | 0 | 0 | 0 | 1: `TestNegotiateV2RejectsFilterSetByRound`; 2: `TestNegotiateV2RejectsFilterSetByRound`; 3: `TestNegotiateV2RejectsFilterSetByRound` |
| `go-git-short-fetch-response` | screen 1 | A | 1 | 0 | 0 | 0 |  |
| `go-git-short-fetch-response` | screen 1 | B | 2 | 0 | 0 | 0 | 1: `TestFetchV2ReportsEmptyResponseCutShort`; 2: `TestFetchV2ReportsEmptyResponseCutShort` |
| `go-git-short-fetch-response` | screen 1 | C | 1 | 0 | 0 | 0 | 1: `TestFetchV2ReportsEmptyResponseCutShort` |
| `go-git-short-fetch-response` | screen 2 | A | 1 | 0 | 0 | 0 | 1: `TestFetchArgsEncodeFollowsGitArgumentOrder`, `TestFetchOutputDecodeAcceptsEmptyResponse`, `TestFetchOutputDecodeClearsReusedOutput`, `TestFetchOutputDecodeConformance`, `TestFetchOutputDecodeRejectsResponseWithoutSection` |
| `go-git-short-fetch-response` | screen 2 | B | 2 | 0 | 0 | 0 | 1: `TestFetchArgsEncodeFollowsGitArgumentOrder`, `TestFetchOutputDecodeConformance`, `TestFetchOutputDecodeRejectsResponseWithoutSection`, `TestFetchV2ReportsEmptyResponseCutShort`; 2: `TestFetchArgsEncodeFollowsGitArgumentOrder`, `TestFetchOutputDecodeConformance`, `TestFetchOutputDecodeRejectsResponseWithoutSection`, `TestFetchV2ReportsEmptyResponseCutShort` |
| `go-git-short-fetch-response` | screen 2 | C | 1 | 0 | 0 | 0 | 1: `TestFetchArgsEncodeFollowsGitArgumentOrder`, `TestFetchOutputDecodeConformance`, `TestFetchOutputDecodeRejectsResponseWithoutSection`, `TestFetchV2ReportsEmptyResponseCutShort` |
| `go-git-short-fetch-response` | baseline | A | 3 | 0 | 0 | 0 | 1: `TestFetchArgsEncodeFollowsGitArgumentOrder`, `TestFetchOutputDecodeAcceptsEmptyResponse`, `TestFetchOutputDecodeClearsReusedOutput`, `TestFetchOutputDecodeConformance`, `TestFetchOutputDecodeRejectsResponseWithoutSection`; 2: `TestFetchArgsEncodeFollowsGitArgumentOrder`, `TestFetchOutputDecodeAcceptsEmptyResponse`, `TestFetchOutputDecodeClearsReusedOutput`, `TestFetchOutputDecodeConformance`, `TestFetchOutputDecodeRejectsResponseWithoutSection`; 3: `TestFetchArgsEncodeFollowsGitArgumentOrder`, `TestFetchOutputDecodeAcceptsEmptyResponse`, `TestFetchOutputDecodeClearsReusedOutput`, `TestFetchOutputDecodeConformance`, `TestFetchOutputDecodeRejectsResponseWithoutSection` |
| `go-git-short-fetch-response` | baseline | B | 2 | 0 | 0 | 1 | 1: `TestFetchArgsEncodeFollowsGitArgumentOrder`, `TestFetchOutputDecodeConformance`, `TestFetchOutputDecodeRejectsResponseWithoutSection`, `TestFetchV2ReportsEmptyResponseCutShort`; 2: `TestFetchArgsEncodeFollowsGitArgumentOrder`, `TestFetchOutputDecodeConformance`, `TestFetchOutputDecodeRejectsResponseWithoutSection`, `TestFetchV2ReportsEmptyResponseCutShort` |
| `go-git-short-fetch-response` | baseline | C | 3 | 0 | 0 | 0 | 1: `TestFetchArgsEncodeFollowsGitArgumentOrder`, `TestFetchOutputDecodeConformance`, `TestFetchOutputDecodeRejectsResponseWithoutSection`, `TestFetchV2ReportsEmptyResponseCutShort`; 2: `TestFetchArgsEncodeFollowsGitArgumentOrder`, `TestFetchOutputDecodeConformance`, `TestFetchOutputDecodeRejectsResponseWithoutSection`, `TestFetchV2ReportsEmptyResponseCutShort`; 3: `TestFetchArgsEncodeFollowsGitArgumentOrder`, `TestFetchOutputDecodeConformance`, `TestFetchOutputDecodeRejectsResponseWithoutSection`, `TestFetchV2ReportsEmptyResponseCutShort` |
| `isort-semicolon-directives` | screen 2 | A | 1 | 0 | 0 | 0 | 1: `localgauge_verify.py` |
| `isort-semicolon-directives` | screen 2 | B | 2 | 0 | 0 | 0 | 1: `localgauge_verify.py`; 2: `localgauge_verify.py` |
| `isort-semicolon-directives` | screen 2 | C | 1 | 0 | 0 | 0 | 1: `localgauge_verify.py` |
| `isort-semicolon-directives` | baseline | A | 3 | 0 | 0 | 0 | 1: `localgauge_verify.py`; 2: `localgauge_verify.py`; 3: `localgauge_verify.py` |
| `isort-semicolon-directives` | baseline | B | 2 | 0 | 0 | 1 | 1: `localgauge_verify.py`; 2: `localgauge_verify.py` |
| `isort-semicolon-directives` | baseline | C | 3 | 0 | 0 | 0 | 1: `localgauge_verify.py`; 2: `localgauge_verify.py`; 3: `localgauge_verify.py` |
| `opa-lucene-solr-filters` | long-task pilot | A | 1 | 0 | 0 | 0 |  |
| `opa-lucene-solr-filters` | long-task pilot | B | 0 | 0 | 2 | 0 |  |
| `opa-lucene-solr-filters` | long-task pilot | C | 1 | 0 | 0 | 0 |  |
| `opa-lucene-solr-filters` | baseline | A | 3 | 0 | 0 | 0 | 1: `TestPilotCompileFiltersLuceneFutureNot`, `TestPilotCompileFiltersLuceneMultiValued`, `TestPilotCompileFiltersLuceneOneDocument`, `TestPilotCompileFiltersLuceneSchema`, `TestPilotCompileFiltersLuceneTranslationError`, `TestPilotCompileHandlerLuceneNotInMultitarget`, `TestPilotCompileHandlerLuceneSchemaAnnotation`, `TestPilotCompileLuceneNotCombined`; 2: `TestPilotCompileFiltersLuceneMultiValued`, `TestPilotCompileFiltersLuceneOneDocument`, `TestPilotCompileFiltersLuceneSchema`, `TestPilotCompileFiltersLuceneTranslationError`, `TestPilotCompileHandlerLuceneNotInMultitarget`, `TestPilotCompileHandlerLuceneSchemaAnnotation`, `TestPilotCompileLuceneNotCombined`; 3: `TestPilotCompileFiltersLuceneFutureNot`, `TestPilotCompileFiltersLuceneMultiValued`, `TestPilotCompileFiltersLuceneOneDocument`, `TestPilotCompileFiltersLuceneSchema`, `TestPilotCompileFiltersLuceneTranslationError`, `TestPilotCompileHandlerLuceneNotInMultitarget`, `TestPilotCompileHandlerLuceneSchemaAnnotation`, `TestPilotCompileLuceneNotCombined` |
| `opa-lucene-solr-filters` | baseline | B | 1 | 0 | 2 | 0 | 2: `TestPilotCompileFiltersLuceneFutureNot`, `TestPilotCompileFiltersLuceneMultiValued`, `TestPilotCompileFiltersLuceneOneDocument`, `TestPilotCompileFiltersLuceneSchema`, `TestPilotCompileFiltersLuceneTranslationError`, `TestPilotCompileHandlerLucene`, `TestPilotCompileHandlerLuceneNotInMultitarget`, `TestPilotCompileHandlerLuceneSchemaAnnotation`, `TestPilotCompileLuceneNotCombined` |
| `opa-lucene-solr-filters` | baseline | C | 3 | 0 | 0 | 0 | 1: `TestPilotCompileFiltersLuceneFutureNot`, `TestPilotCompileFiltersLuceneMultiValued`, `TestPilotCompileFiltersLuceneOneDocument`, `TestPilotCompileFiltersLuceneSchema`, `TestPilotCompileFiltersLuceneTranslationError`, `TestPilotCompileHandlerLucene`, `TestPilotCompileHandlerLuceneNotInMultitarget`, `TestPilotCompileHandlerLuceneSchemaAnnotation`, `TestPilotCompileLuceneNotCombined`; 2: `TestPilotCompileFiltersLuceneFutureNot`, `TestPilotCompileFiltersLuceneMultiValued`, `TestPilotCompileFiltersLuceneOneDocument`, `TestPilotCompileFiltersLuceneSchema`, `TestPilotCompileFiltersLuceneTranslationError`, `TestPilotCompileHandlerLuceneNotInMultitarget`, `TestPilotCompileHandlerLuceneSchemaAnnotation`, `TestPilotCompileLuceneNotCombined`; 3: `TestPilotCompileFiltersLuceneFutureNot`, `TestPilotCompileFiltersLuceneMultiValued`, `TestPilotCompileFiltersLuceneOneDocument`, `TestPilotCompileFiltersLuceneSchema`, `TestPilotCompileFiltersLuceneTranslationError`, `TestPilotCompileHandlerLucene`, `TestPilotCompileHandlerLuceneNotInMultitarget`, `TestPilotCompileHandlerLuceneSchemaAnnotation`, `TestPilotCompileLuceneNotCombined` |
| `bubbletea-program-resume` | screen 1 | A | 1 | 0 | 0 | 0 |  |
| `bubbletea-program-resume` | screen 1 | B | 2 | 0 | 0 | 0 |  |
| `bubbletea-program-resume` | screen 1 | C | 1 | 0 | 0 | 0 |  |
| `bubbletea-program-resume` | screen 2 | A | 1 | 0 | 0 | 0 | 1: `TestExecProcessProgramResumeToken` |
| `bubbletea-program-resume` | screen 2 | B | 2 | 0 | 0 | 0 | 1: `TestExecProcessProgramResumeToken`; 2: `TestExecProcessProgramResumeToken` |
| `bubbletea-program-resume` | screen 2 | C | 1 | 0 | 0 | 0 | 1: `TestExecProcessProgramResumeToken` |
| `werkzeug-cookie-environment` | screen 2 | A | 1 | 1 | 0 | 0 |  |
| `werkzeug-cookie-environment` | screen 2 | B | 2 | 2 | 0 | 0 |  |
| `werkzeug-cookie-environment` | screen 2 | C | 1 | 1 | 0 | 0 |  |
| `werkzeug-http-exception-responses` | screen 2 | A | 1 | 1 | 0 | 0 |  |
| `werkzeug-http-exception-responses` | screen 2 | B | 2 | 2 | 0 | 0 |  |
| `werkzeug-http-exception-responses` | screen 2 | C | 1 | 1 | 0 | 0 |  |
| `werkzeug-http-exception-responses-terse` | terse screen | A | 2 | 0 | 0 | 0 | 1: `localgauge_verify.py`; 2: `localgauge_verify.py` |
| `werkzeug-http-exception-responses-terse` | terse screen | B | 2 | 0 | 0 | 0 | 1: `localgauge_verify.py`; 2: `localgauge_verify.py` |
| `werkzeug-http-exception-responses-terse` | terse screen | C | 2 | 0 | 0 | 0 | 1: `localgauge_verify.py`; 2: `localgauge_verify.py` |
| `protobom-cyclonedx-license-roundtrip-terse` | terse screen | A | 2 | 0 | 0 | 0 | 1: `TestPilotCDXRoundTrip`, `TestPilotListedExpressions`; 2: `TestPilotCDXRoundTrip`, `TestPilotListedExpressions` |
| `protobom-cyclonedx-license-roundtrip-terse` | terse screen | B | 2 | 0 | 0 | 0 | 1: `TestPilotCDXRoundTrip`, `TestPilotListedExpressions`; 2: `TestPilotCDXRoundTrip`, `TestPilotListedExpressions` |
| `protobom-cyclonedx-license-roundtrip-terse` | terse screen | C | 2 | 0 | 0 | 0 | 1: `TestPilotCDXRoundTrip`, `TestPilotListedExpressions`; 2: `TestPilotCDXRoundTrip`, `TestPilotListedExpressions` |

## Issue #98 comment: Name-check holdbacks

| Task | Run | Model | Judged | Passes | Infra | Unrun | Failing hidden tests by attempt |
| --- | --- | --- | ---: | ---: | ---: | ---: | --- |
| `anyio-send-socket-descriptors` | screen 2 | A | 1 | 1 | 0 | 0 |  |
| `anyio-send-socket-descriptors` | screen 2 | B | 2 | 2 | 0 | 0 |  |
| `anyio-send-socket-descriptors` | screen 2 | C | 1 | 1 | 0 | 0 |  |
| `anyio-send-socket-descriptors` | baseline | A | 3 | 3 | 0 | 0 |  |
| `anyio-send-socket-descriptors` | baseline | B | 2 | 2 | 0 | 1 |  |
| `anyio-send-socket-descriptors` | baseline | C | 3 | 3 | 0 | 0 |  |
| `anyio-token-schedule-terse` | terse screen | A | 2 | 2 | 0 | 0 |  |
| `anyio-token-schedule-terse` | terse screen | B | 1 | 1 | 1 | 0 |  |
| `anyio-token-schedule-terse` | terse screen | C | 1 | 1 | 1 | 0 |  |
| `anyio-token-schedule-terse` | baseline | A | 3 | 3 | 0 | 0 |  |
| `anyio-token-schedule-terse` | baseline | B | 2 | 2 | 0 | 1 |  |
| `anyio-token-schedule-terse` | baseline | C | 3 | 3 | 0 | 0 |  |
| `babel-zoneinfo-default` | screen 1 | A | 1 | 1 | 0 | 0 |  |
| `babel-zoneinfo-default` | screen 1 | B | 2 | 2 | 0 | 0 |  |
| `babel-zoneinfo-default` | screen 1 | C | 1 | 1 | 0 | 0 |  |
| `babel-zoneinfo-default` | baseline | A | 3 | 3 | 0 | 0 |  |
| `babel-zoneinfo-default` | baseline | B | 2 | 2 | 0 | 1 |  |
| `babel-zoneinfo-default` | baseline | C | 3 | 3 | 0 | 0 |  |
| `bubbletea-cap-redundant-flushes` | screen 1 | A | 1 | 1 | 0 | 0 |  |
| `bubbletea-cap-redundant-flushes` | screen 1 | B | 2 | 2 | 0 | 0 |  |
| `bubbletea-cap-redundant-flushes` | screen 1 | C | 1 | 1 | 0 | 0 |  |
| `bubbletea-cap-redundant-flushes` | baseline | A | 3 | 3 | 0 | 0 |  |
| `bubbletea-cap-redundant-flushes` | baseline | B | 2 | 2 | 0 | 1 |  |
| `bubbletea-cap-redundant-flushes` | baseline | C | 3 | 3 | 0 | 0 |  |
| `bubbletea-subprocess-view` | screen 1 | A | 1 | 1 | 0 | 0 |  |
| `bubbletea-subprocess-view` | screen 1 | B | 1 | 1 | 1 | 0 |  |
| `bubbletea-subprocess-view` | screen 1 | C | 1 | 1 | 0 | 0 |  |
| `bubbletea-subprocess-view` | screen 2 | A | 1 | 1 | 0 | 0 |  |
| `bubbletea-subprocess-view` | screen 2 | B | 2 | 2 | 0 | 0 |  |
| `bubbletea-subprocess-view` | screen 2 | C | 1 | 1 | 0 | 0 |  |
| `bubbletea-subprocess-view` | baseline | A | 3 | 3 | 0 | 0 |  |
| `bubbletea-subprocess-view` | baseline | B | 2 | 2 | 0 | 1 |  |
| `bubbletea-subprocess-view` | baseline | C | 3 | 3 | 0 | 0 |  |
| `pip-local-lock-groups` | screen 1 | A | 0 | 0 | 0 | 1 |  |
| `pip-local-lock-groups` | screen 1 | B | 0 | 0 | 0 | 2 |  |
| `pip-local-lock-groups` | screen 1 | C | 0 | 0 | 0 | 1 |  |
| `pip-local-lock-groups` | screen 2 | A | 1 | 1 | 0 | 0 |  |
| `pip-local-lock-groups` | screen 2 | B | 2 | 2 | 0 | 0 |  |
| `pip-local-lock-groups` | screen 2 | C | 1 | 1 | 0 | 0 |  |
| `pip-local-lock-groups` | baseline | A | 3 | 3 | 0 | 0 |  |
| `pip-local-lock-groups` | baseline | B | 2 | 2 | 0 | 1 |  |
| `pip-local-lock-groups` | baseline | C | 3 | 3 | 0 | 0 |  |
| `pip-local-lock-groups-terse` | terse screen | A | 1 | 1 | 1 | 0 |  |
| `pip-local-lock-groups-terse` | terse screen | B | 1 | 1 | 1 | 0 |  |
| `pip-local-lock-groups-terse` | terse screen | C | 2 | 2 | 0 | 0 |  |
| `pip-local-lock-groups-terse` | baseline | A | 3 | 3 | 0 | 0 |  |
| `pip-local-lock-groups-terse` | baseline | B | 2 | 2 | 0 | 1 |  |
| `pip-local-lock-groups-terse` | baseline | C | 3 | 3 | 0 | 0 |  |

## PR #100: Seven selected tasks

The three-attempt baseline used the same selected fixture versions, before PR #99 added `gofmt` to Go task preparation. It recorded 42 passes in 52 judged slots, with 5 infra and 6 unrun slots. These rows are not a post-#99 baseline.

| Task | Run | Model | Judged | Passes | Infra | Unrun | Failing hidden tests by attempt |
| --- | --- | --- | ---: | ---: | ---: | ---: | --- |
| `anyio-async-portal-call` | baseline | A | 3 | 2 | 0 | 0 |  |
| `anyio-async-portal-call` | baseline | B | 2 | 2 | 0 | 1 |  |
| `anyio-async-portal-call` | baseline | C | 3 | 3 | 0 | 0 |  |
| `anyio-async-portal-call-terse` | baseline | A | 1 | 0 | 2 | 0 |  |
| `anyio-async-portal-call-terse` | baseline | B | 2 | 1 | 0 | 1 | 2: `localgauge_verify.py` |
| `anyio-async-portal-call-terse` | baseline | C | 3 | 0 | 0 | 0 | 1: `localgauge_verify.py`; 2: `localgauge_verify.py`; 3: `localgauge_verify.py` |
| `babel-po-concat-context` | baseline | A | 3 | 2 | 0 | 0 | 1: `localgauge_verify.py` |
| `babel-po-concat-context` | baseline | B | 2 | 0 | 0 | 1 | 1: `localgauge_verify.py`; 2: `localgauge_verify.py` |
| `babel-po-concat-context` | baseline | C | 3 | 3 | 0 | 0 |  |
| `lazygit-commit-message-overlay` | baseline | A | 3 | 3 | 0 | 0 |  |
| `lazygit-commit-message-overlay` | baseline | B | 2 | 2 | 1 | 0 |  |
| `lazygit-commit-message-overlay` | baseline | C | 3 | 3 | 0 | 0 |  |
| `lazygit-commit-message-overlay-terse` | baseline | A | 3 | 3 | 0 | 0 |  |
| `lazygit-commit-message-overlay-terse` | baseline | B | 0 | 0 | 2 | 1 |  |
| `lazygit-commit-message-overlay-terse` | baseline | C | 3 | 2 | 0 | 0 | 1: `TestPilotCommitMessageTerminal` |
| `lipgloss-32bit-style-flags` | baseline | A | 3 | 3 | 0 | 0 |  |
| `lipgloss-32bit-style-flags` | baseline | B | 2 | 2 | 0 | 1 |  |
| `lipgloss-32bit-style-flags` | baseline | C | 3 | 3 | 0 | 0 |  |
| `protobom-cyclonedx-license-roundtrip` | baseline | A | 3 | 3 | 0 | 0 |  |
| `protobom-cyclonedx-license-roundtrip` | baseline | B | 2 | 2 | 0 | 1 |  |
| `protobom-cyclonedx-license-roundtrip` | baseline | C | 3 | 3 | 0 | 0 |  |
