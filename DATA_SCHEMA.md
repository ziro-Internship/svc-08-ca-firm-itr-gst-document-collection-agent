# Data Schema (Day 3)

All data is synthetic. No real people or actual client information is used.

## Tables

### 1. Firms

Stores information about CA firms using the agent.

| Field | Type | Example | Notes |
|---|---|---|---|
| firm_id | text | F001 | Primary key |
| firm_name | text | ABC Tax Consultants | Fake firm name |
| city | text | Hyderabad | Firm location |
| email | text | contact@abc.example | Contact email |

### 2. Users

Stores CA firm employees and their roles.

| Field | Type | Example | Notes |
|---|---|---|---|
| user_id | text | U001 | Primary key |
| firm_id | text | F001 | Reference to firms |
| name | text | Rahul Sharma | Fake name |
| role | text | CA | CA, assistant or admin |
| email | text | rahul@example.com | Fake email |

### 3. Clients

Stores information about clients whose tax documents are managed by the firm.

| Field | Type | Example | Notes |
|---|---|---|---|
| client_id | text | C001 | Primary key |
| firm_id | text | F001 | Reference to firms |
| name | text | Ananya Rao | Fake name |
| city | text | Hyderabad | Client location |
| client_type | text | Individual | Individual or business |
| email | text | ananya@example.com | Fake email |

### 4. Filing Requirements

Stores the documents required for ITR and GST filing.

| Field | Type | Example | Notes |
|---|---|---|---|
| requirement_id | text | R001 | Primary key |
| client_id | text | C001 | Reference to clients |
| filing_type | text | ITR | ITR or GST |
| financial_year | text | 2025-26 | Financial year |
| document_name | text | Form 16 | Required document |
| status | text | pending | Pending, submitted or verified |

### 5. Documents

Stores information about documents received from clients.

| Field | Type | Example | Notes |
|---|---|---|---|
| document_id | text | D001 | Primary key |
| client_id | text | C001 | Reference to clients |
| requirement_id | text | R001 | Reference to filing requirements |
| file_name | text | form16.pdf | Fake filename |
| document_type | text | Income Proof | Document category |
| upload_date | date | 2026-12-10 | Upload date |
| status | text | submitted | Submitted, verified or rejected |

### 6. Follow-ups

Stores reminders for clients who have not submitted required documents.

| Field | Type | Example | Notes |
|---|---|---|---|
| followup_id | text | FU001 | Primary key |
| client_id | text | C001 | Reference to clients |
| requirement_id | text | R001 | Related requirement |
| message | text | Please submit Form 16 | Follow-up message |
| scheduled_date | date | 2026-12-18 | Planned date |
| status | text | pending | Pending, approved, sent or cancelled |

### 7. Approvals

Stores human approval records for agent actions.

| Field | Type | Example | Notes |
|---|---|---|---|
| approval_id | text | A001 | Primary key |
| user_id | text | U001 | Reference to users |
| followup_id | text | FU001 | Related follow-up |
| action_type | text | send_message | Action requiring approval |
| status | text | pending | Pending, approved or rejected |
| reviewed_at | date | 2026-12-18 | Review date |

## Sample rows

### Firms

| firm_id | firm_name | city |
|---|---|---|
| F001 | ABC Tax Consultants | Hyderabad |
| F002 | Bright Tax Services | Bengaluru |
| F003 | Smart Accounts | Chennai |

### Users

| user_id | firm_id | name | role |
|---|---|---|---|
| U001 | F001 | Rahul Sharma | CA |
| U002 | F001 | Priya Reddy | Assistant |
| U003 | F002 | Arjun Kumar | Admin |

### Clients

| client_id | firm_id | name | city |
|---|---|---|---|
| C001 | F001 | Ananya Rao | Hyderabad |
| C002 | F001 | Vikram Enterprises | Hyderabad |
| C003 | F002 | Neha Verma | Bengaluru |

### Filing Requirements

| requirement_id | client_id | filing_type | document_name | status |
|---|---|---|---|---|
| R001 | C001 | ITR | Form 16 | pending |
| R002 | C001 | ITR | Bank Statement | submitted |
| R003 | C002 | GST | Sales Invoices | verified |
| R004 | C003 | ITR | Form 16 | submitted |

### Documents

| document_id | client_id | requirement_id | file_name | status |
|---|---|---|---|---|
| D001 | C001 | R002 | bank_statement.pdf | submitted |
| D002 | C002 | R003 | sales_invoices.pdf | verified |
| D003 | C003 | R004 | form16.pdf | submitted |

### Follow-ups

| followup_id | client_id | requirement_id | message | status |
|---|---|---|---|---|
| FU001 | C001 | R001 | Please submit Form 16 | pending |
| FU002 | C002 | R003 | Please review your GST documents | approved |
| FU003 | C003 | R004 | Document received successfully | sent |

### Approvals

| approval_id | user_id | followup_id | action_type | status |
|---|---|---|---|---|
| A001 | U001 | FU001 | send_message | pending |
| A002 | U001 | FU002 | send_message | approved |
| A003 | U003 | FU003 | send_message | approved |

## How tables connect

```text
Firms
  |
  |--- Users
  |
  |--- Clients
         |
         |--- Filing Requirements
         |        |
         |        |--- Documents
         |        |
         |        |--- Follow-ups
         |                  |
         |                  |--- Approvals
```

### Foreign key relationships

- users.firm_id -> firms.firm_id
- clients.firm_id -> firms.firm_id
- filing_requirements.client_id -> clients.client_id
- documents.client_id -> clients.client_id
- documents.requirement_id -> filing_requirements.requirement_id
- followups.client_id -> clients.client_id
- followups.requirement_id -> filing_requirements.requirement_id
- approvals.user_id -> users.user_id
- approvals.followup_id -> followups.followup_id

## Data Rules

1. All records must contain synthetic information.
2. Every client must belong to a CA firm.
3. Every document must belong to a client and a filing requirement.
4. Missing documents should be marked as pending.
5. Follow-up messages must receive human approval before being sent.
6. Rejected documents should be reviewed before requesting resubmission.
7. Client information must remain separate between firms.