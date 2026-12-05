# Manual public endpoint smoke checks

Keep live probes separate from offline CI. Use generic queries only, no account/customer data, credentials in logs, installations or persistent registration. Record date, client/version, endpoint, transport, tool name, arguments, errors and whether useful official URLs/text arrived. Discovery alone does not prove a search works.

1. Use connected tools or an available supported Streamable HTTP client. Discover `tools/list` and inspect the complete schema; check status, not just exit code. For MCPorter: `mcporter list <endpoint> --schema --all-parameters --json`.
2. Select one read-only search per vendor below, adjusting arguments to the live schema. Use the call form in [setup](../references/setup.md), consuming complete output before selecting evidence. Validate JSON; text-only MCPorter output can fail this check, as documented there. Never evaluate inspected JavaScript as code.
3. If excerpts lack evidence, read an exact official URL/resource name returned by search. Check errors and scope; do not infer GA or unsupported status from silence.
4. Record blocked authentication, rate limits, timeouts, schema changes and formatting failures as gaps. Stop on 429/repeated timeouts. Clean temporary response files.

| Vendor | Tool | Example arguments |
| --- | --- | --- |
| Microsoft | `microsoft_docs_search` | `{"query":"Azure Functions hosting plans timeout"}` |
| AWS | `aws___search_documentation` | `{"search_phrase":"Lambda maximum function timeout","limit":3}` |
| Google | `search_documents` | `{"query":"Cloud Storage bucket creation"}` |
| Cloudflare | `search_cloudflare_documentation` | `{"query":"Workers CPU time limits"}` |
| OpenAI | `search_openai_docs` | `{"query":"Responses API streaming","limit":2}` |
| Anthropic | `search_docs` | `{"query":"Messages API streaming","limit":2}` |

For raw HTTP evidence, inspect `Content-Type`, consume complete JSON or SSE, join multiline `data:` fields and match the response ID. Prefer an existing client for initialize/initialized, version/session headers and recovery; direct endpoint acceptance is not a universal compatibility guarantee. Never retain session header values in a report.

For release acceptance, also run the exported package through the offline helper tests and its actual CLI redirect path. The local HTTPS-to-HTTP regression uses the existing `openssl` command to generate an ephemeral test certificate, trusts only that test certificate and keeps hostname verification enabled. Report a skipped TLS check explicitly; no real API key is needed. Temporary test certificates are deleted by the fixture. Verify package bytes against the frozen release commit before any publication.

These are availability/schema probes, not a model-quality benchmark or a guarantee about future server behavior.
