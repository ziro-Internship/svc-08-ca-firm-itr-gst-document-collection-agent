# DATA CARD – Synthetic CA Firm ITR/GST Dataset

## 1. Dataset Overview

This dataset was created for the CA Firm ITR/GST Document Collection Agent project.

It contains fictional Indian CA firms, employees, clients, filing requirements, documents, follow-ups and approval records.

The dataset is intended for development, testing and demonstration purposes.

**All records are synthetic. No real personal or business information is used.**

## 2. Data Generation Method

- **Programming language:** Python 3.12
- **Synthetic data library:** Faker
- **Locale:** en_IN
- **Primary AI provider:** Google Gemini
- **Intended backup provider:** Groq (HTTP 403; not yet verified)
- **Fallback:** Offline rule-based message templates
- **Output format:** JSON
- **Random seed:** 42 (default)
- **Client records generated:** 200

Faker was used to generate Indian-style names and structured synthetic records.

Google Gemini successfully generated eight professional follow-up message templates. Groq returned HTTP 403 during testing, so its backup integration remains unresolved.

The offline templates are available as a fallback if both providers fail.

## 3. Dataset Summary

| Dataset | Records |
|---|---:|
| Firms | 5 |
| Users | 15 |
| Clients | 200 |
| Filing Requirements | 600 |
| Documents | 395 |
| Follow-ups | 205 |
| Approvals | 205 |
| **Total** | **1,625** |

## 4. Dataset Descriptions

### Firms

Contains synthetic CA firm details, including firm ID, name, city and email.

### Users

Contains CA firm employees with roles such as CA, Assistant and Admin.

### Clients

Contains individual and business clients associated with CA firms.

### Filing Requirements

Contains ITR and GST filing requirements, financial years, document names and submission statuses.

### Documents

Contains synthetic document metadata, including file names, document types, upload dates and statuses.

### Follow-ups

Contains messages generated using Google Gemini or offline fallback templates for pending client document requirements.

### Approvals

Contains approval records associated with follow-up messages, including the responsible user, action type, approval status and review date.

## 5. Data Relationships

The datasets follow the relationships defined in `DATA_SCHEMA.md`.

- Users belong to firms.
- Clients belong to firms.
- Filing requirements belong to clients.
- Documents reference clients and filing requirements.
- Follow-ups reference clients and filing requirements.
- Approvals reference users and follow-ups.

Approval users are selected from the same CA firm as the associated client.

## 6. Data Quality and Validation

The generated datasets were checked using a Python validation script.

**Validation results:**

- Total validation checks: 10
- Passed: 10
- Failed: 0

The following were verified:

- Valid firm references for users and clients.
- Valid client references for requirements, documents and follow-ups.
- Valid requirement references for documents and follow-ups.
- Valid user and follow-up references for approvals.
- Consistency between approval status and review dates.

All seven JSON files were successfully generated and loaded.

## 7. Known Limitations

- All records are fictional and do not represent actual CA firm operations.
- Filing statuses are generated using predefined probabilities.
- Document metadata is synthetic; actual document contents are not included.
- Follow-up messages are generated from reusable templates.
- Approval outcomes are randomly generated for testing.
- Groq backup integration requires further investigation because of the HTTP 403 response.
- The dataset does not represent every possible ITR or GST compliance scenario.

## 8. Intended Use

This dataset is intended for:

- Testing document collection workflows.
- Developing client and firm management features.
- Testing missing document identification.
- Testing follow-up message generation.
- Testing human approval workflows.
- Demonstrating synthetic CA firm operations.

## 9. Privacy and Security

No real client names, personal identifiers, financial records or confidential CA firm information are included.

The dataset must not be treated as real financial or compliance data.

## 10. Conclusion

The Day 4 synthetic data generation process successfully produced seven JSON datasets containing 1,625 fictional records.

All 10 relationship and approval consistency checks passed.

Google Gemini successfully generated the follow-up message templates, while an offline fallback remains available.

The generated datasets are ready for further development and testing of the CA Firm ITR/GST Document Collection Agent.