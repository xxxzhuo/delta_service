# Delta Customer Request Service

This package is the backend-service boundary for the Delta after-sales repair
workflow.  It wraps the verified `delta_customer_request.core` business stages with an API-friendly
interface for external projects:

- frontend request dictionaries are accepted directly,
- reference data is injected as a `ReferenceDataSnapshot` or provider,
- workflow results are returned as JSON-serializable objects,
- intermediate artifacts are optional and sink-driven,
- the old case-runner paths (`case_dir`, `request_path`, `output_dir`) are not
  part of the public API.

## Public Entry Point

```python
from pathlib import Path

from delta_customer_request import ExcelReferenceDataProvider, process_customer_request

provider = ExcelReferenceDataProvider(Path("inputs"), snapshot_id="excel-dev")
result = process_customer_request(
    request={
        "request_id": "REQ-001",
        "request_date": "2026-05-31",
        "car_id": "青KDC015",
        "description": "弯臂断",
        "service_suspension": False,
    },
    reference_data=provider,
    trace_id="http-request-id",
)

payload = result.to_dict()
```

`payload` can be returned directly to a frontend route.  Its top-level shape is:

```json
{
  "status": "completed",
  "trace_id": "http-request-id",
  "data_snapshot_id": "excel-dev",
  "request_id": "REQ-001",
  "order": {},
  "human_fallback": null,
  "waiting_spare": null,
  "analysis": {},
  "warnings": [],
  "decisions": [],
  "artifacts": {},
  "errors": []
}
```

When automation cannot safely produce an order, the response remains
dispatcher-reviewable instead of hiding the failure. `human_fallback` and
`waiting_spare` payloads include `manual_review_reasons`; the top-level trace
also carries `warnings` for non-fatal degradations such as missing pricing,
missing distance rows, local embedding/search failures, or LLM fallback. Failed
business lookups that should still enter review, such as missing vehicle data,
missing parts sheets, or missing senior technician candidates, set
`errors[].requires_human_review = true` and include details explaining what data
or schedule table needs attention.

## Reference Data

The service does not know whether lookup data came from Excel, 简道云, a
database, or a cache.  It only needs a `ReferenceDataSnapshot`.

- `ExcelReferenceDataProvider` keeps compatibility with current workbook files.
- `InMemoryReferenceDataCache` stores the latest active snapshot.
- `JiandaoyunReferenceDataSync` models the background refresh boundary: callers
  provide a fetcher and a mapper, and request processing reads from the cache.

## Artifacts

By default, `process_customer_request` does not write files.  For debugging or
auditing, pass a sink:

```python
from delta_customer_request.artifacts.memory import MemoryArtifactSink

sink = MemoryArtifactSink()
result = process_customer_request(
    request=request_payload,
    reference_data=snapshot,
    artifact_sink=sink,
)
```

The result envelope includes artifact references such as `memory://order`.

## Compatibility

The service adds corrected public fields like `emergency_grade` and
`fastest_response`.  By default it also keeps legacy statement-derived aliases
such as `emregency_grade` and `fatest_response`; set
`ServiceConfig(emit_legacy_aliases=False)` to emit only corrected API fields.

`analysis.proposals` contains every distinct dispatcher-review proposal the
workflow can produce. Non-senior requests keep one `cost_optimized` proposal;
senior requests may additionally include fastest-response and
`original_assignee` proposals, de-duplicated by technician.

Historical matching extracts the labeled `问题描述：...` segment when callers pass
a host-composed display description.  This keeps customer/location metadata from
diluting repair-history similarity.  Material matching is intentionally
conservative by default (`material_match_threshold=0.6`): weak current-vehicle
parts guesses, ambiguous same-family candidates, and missing `一料多码.xlsx`
entries are returned as `human_fallback.spare_unknown` so the dispatcher can
confirm or replace them before a work order is issued.  The companion
`spare_match_review` list explains each historical material, historical code,
selected current vehicle-sheet candidate, candidate code, code-map status, and
alternate candidates.

Local semantic retrieval is optional at runtime. If the configured embedding
provider/model cannot load, history retrieval falls back to the deterministic
textual ranker and records `history_semantic_error`; material matching keeps the
deterministic candidate list and records `material_embedding_error` if provider
trace loading fails. LLM refinements follow the same non-fatal pattern when
`LLMConfig.fallback_to_textual` is enabled.

When local semantic retrieval is available, history search still keeps a hybrid
candidate pool: embedding results are merged with the deterministic textual top
matches before final reranking. This prevents exact historical precedents from
being dropped merely because the embedding first pass missed them. Unknown spare
payloads also keep `name` as the historical material under review; any
current-vehicle sheet guess is exposed separately through `candidate_name` and
`selected_candidate`.

LLM-enabled modes are guardrail modes rather than unconstrained model-only
processing. History LLM audit receives only the bounded ranked candidates and,
when it returns valid candidate ids with sufficient confidence, can reshape the
supporting/weak evidence buckets; otherwise the deterministic buckets remain in
place and the LLM output is kept as audit trace. Issue-analysis LLM prompts are
profile-driven (`concise` or `diagnostic`) and carry a response schema through
`semantic-kernel-lite`; Delta owns the issue-analysis payload serialization,
prompt, and schema while the shared semantic package only supplies the generic
JSON LLM envelope/provider boundary. Material LLM review can recommend a
candidate for the dispatcher but never turns an ambiguous material into an
orderable spare without the normal matcher/code-map checks.

Vehicle plates are normalized before request parsing and workbook loading:
Unicode width is normalized, letters become uppercase, and separators such as
spaces, dots, middle dots, and hyphens are removed.  This lets customer inputs
like `青K.DZ020` resolve to workbook keys such as `青KDZ020`.

Repair-history Excel rows with a blank after-sales request id are treated as
continuation material rows for the previous request.  The public analysis
payload includes `similar_cases` with at most three dispatcher-safe history
summaries: request id, issue type, similarity, and historical spare lines.
