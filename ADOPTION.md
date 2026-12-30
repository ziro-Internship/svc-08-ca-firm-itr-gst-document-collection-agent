# Client Adoption Kit

## CA Firm ITR/GST Document Collection Agent

This adoption kit explains how another CA firm can configure and run the agent without changing its application code.

## 1. Client Configuration

Open `config/client.yaml` and update the firm-specific settings:

```yaml
firm_id: F001
firm_name: ABC Tax Consultants
business_type: CA Firm
city: Hyderabad
language: en
timezone: Asia/Kolkata
contact_hours: "09:00-21:00"
currency: INR

needs_approval:
  - send_message
```

Each deployment should use the correct firm ID from the available firm records.

## 2. Prepare Client Data

Prepare the firm's information using the structure documented in `DATA_SCHEMA.md`.

The application uses the following datasets:

- Firms
- Users
- Clients
- Filing Requirements
- Documents
- Follow-ups
- Approvals
- Payments

Use only authorised client information. Do not mix records between firms.

## 3. Configure Environment Variables

Create a `.env` file using `.env.example` as a reference.

Configure the required LLM provider and API key.

Optional Langfuse tracing credentials can also be configured.

Never commit `.env` or expose API credentials.

## 4. Run the Application

Using Docker:

```bash
docker compose up --build
```

Open the browser-based chat interface at:

```text
http://localhost:8000
```

Health check:

```text
http://localhost:8000/health
```

## 5. Client Swap Test

The same application was tested with two different synthetic CA firms.

| Setting | First Firm | Second Firm |
|---|---|---|
| Firm name | ABC Tax Consultants | Bright Tax Services |
| Firm ID | F001 | F002 |
| Test client | C0001 | C0003 |
| Client name | Chakradev Kari | Lajita Mall |
| Result | Successful | Successful |

The test changed the YAML configuration and verified that the corresponding firm's client records could be retrieved.

It also verified that the second firm could not retrieve the first firm's client record.

Automated test:

```bash
pytest -q tests/test_client_config.py
```

Result: 3 tests passed.

## 6. Human Approval

Client-facing messages require human approval before execution.

The current messaging tool is demonstration-only and does not send real messages.

## 7. Deployment Considerations

- Use a separate deployment configuration for each firm.
- Keep each firm's data properly isolated.
- Configure environment variables securely.
- Verify access restrictions before onboarding real client data.
- Use authenticated user or session context for production multi-tenant access.

The current YAML configuration supports a single-firm deployment at a time. It is not a complete multi-tenant authentication system.