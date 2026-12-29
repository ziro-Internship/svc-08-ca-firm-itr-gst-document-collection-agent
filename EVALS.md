# Agent Evaluation Report

## Summary

- Total scenarios: **22**
- Passed: **22**
- Failed: **0**
- Pass rate: **100.0%**
- Evaluation mode: Deterministic OfflineLLM

## Scenario Results

| Scenario | Result | Notes |
|---|---|---|
| search-city | PASS | Passed |
| search-client | PASS | Passed |
| search-document-status | PASS | Passed |
| payment-status | PASS | Passed |
| payment-history | PASS | Passed |
| payment-unknown-client | PASS | Passed |
| missing-documents | PASS | Passed |
| missing-document-check | PASS | Passed |
| document-lookup | PASS | Passed |
| client-files | PASS | Passed |
| calendar-events | PASS | Passed |
| scheduled-followups | PASS | Passed |
| itr-guidance | PASS | Passed |
| gst-guidance | PASS | Passed |
| document-verification | PASS | Passed |
| tax-collection-procedure | PASS | Passed |
| message-approval | PASS | Passed |
| second-message-approval | PASS | Passed |
| general-greeting | PASS | Passed |
| general-help | PASS | Passed |
| general-thanks | PASS | Passed |
| general-question | PASS | Passed |

## Evaluation Scope

- Tool selection and execution
- Payment and document workflows
- Calendar and follow-up retrieval
- ITR/GST knowledge retrieval
- Human approval requirements
- General conversation handling

## Limitations

- OfflineLLM uses predefined routing rules.
- These evaluations do not measure live Gemini response quality.
- Passing evaluations do not establish production security.
- External messaging is demo-only.
