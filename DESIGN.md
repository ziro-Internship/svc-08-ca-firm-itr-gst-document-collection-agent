# Agent Design – CA Firm ITR/GST Document Collection Agent

## 1. Overview

The CA Firm ITR/GST Document Collection Agent helps Chartered Accountant firms manage client document collection, identify missing documents, generate follow-up messages and track approval workflows.

The agent uses LangGraph to coordinate tasks and ensures that important client-facing actions require human approval.

## 2. LangGraph Workflow

```mermaid
flowchart TD
    A([START]) --> B[Receive User Request]
    B --> C[Agent / Intent Classification]
    C --> D[Route Request]

    D --> E[Lookup Client Records]
    D --> F[Check Filing Requirements]
    D --> G[Identify Missing Documents]
    D --> H[Generate Follow-up Message]

    E --> I[Collect Results]
    F --> I
    G --> I
    H --> J[Human Approval Required]

    J -->|Approved| K[Execute Approved Action]
    J -->|Rejected| L[Cancel Action]

    K --> I
    L --> I

    I --> M[Generate Response]
    M --> N([END])
```

## 3. Agent State

The agent maintains shared state throughout the workflow.

| State Key | Description |
|---|---|
| messages | User and agent conversation history |
| user_id | ID of the requesting user |
| firm_id | CA firm associated with the user |
| client_id | Client being processed |
| intent | Classified user request |
| filing_type | ITR or GST |
| requirements | Client filing requirements |
| documents | Available document records |
| missing_documents | Documents that are still pending |
| pending_action | Action waiting for human approval |
| approval_status | Pending, approved or rejected |
| tool_results | Results returned by tools |
| final_response | Final response presented to the user |

## 4. Tools

| Tool | Purpose | Human Approval |
|---|---|---|
| lookup_record | Search client and firm records | No |
| get_filing_requirements | Retrieve ITR/GST requirements | No |
| check_missing_documents | Identify pending documents | No |
| get_document_status | Check document submission status | No |
| generate_followup | Prepare client follow-up messages | No |
| create_followup | Save a follow-up request | Yes |
| send_message | Send a message to a client | Yes |
| update_document_status | Update document verification status | Yes |

## 5. Routing Logic

The agent classifies incoming requests and routes them to the appropriate workflow.

| User Request | Route |
|---|---|
| Find a client | Client lookup |
| Check filing requirements | Requirements lookup |
| Find missing documents | Missing document detection |
| Check document status | Document status lookup |
| Prepare a reminder | Follow-up generation |
| Send a reminder | Human approval workflow |
| Update document status | Human approval workflow |

The agent collects the tool results and prepares a response based on the retrieved information.

## 6. Human Approval Points

Human approval is mandatory before executing important actions that affect clients or official records.

The following actions require approval:

1. Sending follow-up messages to clients.
2. Creating or scheduling client-facing follow-ups.
3. Updating document verification status.
4. Making important changes to client filing records.

### Approval Workflow

- The agent prepares the proposed action.
- The action is submitted for human review.
- An authorised CA or firm administrator reviews it.
- If approved, the action can be executed.
- If rejected, the action is cancelled.
- The approval decision is recorded for tracking.

The agent must never automatically approve or execute restricted actions.

## 7. What the Agent Must Never Do

- Send client messages without human approval.
- Automatically approve its own actions.
- Invent client information or document statuses.
- Access records belonging to another CA firm.
- Share confidential client information.
- Mark documents as verified without authorised confirmation.
- Make official tax filing decisions independently.
- Execute rejected actions.

## 8. Error Handling and Safety

- Handle missing client records without inventing information.
- Report unavailable or incomplete document information.
- Handle tool failures and retry only when appropriate.
- Keep pending actions separate from approved actions.
- Record approval decisions and action outcomes.
- Restrict access according to the user's firm and role.

## 9. Expected Outcome

The agent will help CA firms reduce manual document collection work, identify missing documents faster, prepare professional client reminders and maintain better visibility into filing progress.

Human approval ensures that client-facing actions remain under the control of authorised CA firm employees.