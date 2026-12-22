"""
Day 4: Synthetic data generator for the CA Firm ITR/GST
Document Collection Agent.

All generated records are fictional.

Usage:
    python scripts/generate_data.py --rows 200
    python scripts/generate_data.py --rows 200 --seed 42
"""

import argparse
import json
import os
import random
import re
import urllib.request
import urllib.error

from pathlib import Path
from datetime import date, timedelta

from faker import Faker
from dotenv import load_dotenv


# --------------------------------------------------
# CONFIGURATION
# --------------------------------------------------

BASE_DIR = Path(__file__).resolve().parents[1]
DATA_DIR = BASE_DIR / "data"

load_dotenv(BASE_DIR / ".env")

CITIES = [
    "Hyderabad",
    "Bengaluru",
    "Chennai",
    "Mumbai",
    "Pune",
    "Delhi",
    "Vijayawada",
    "Visakhapatnam",
    "Kochi",
    "Jaipur",
]

FIRM_NAMES = [
    "ABC Tax Consultants",
    "Bright Tax Services",
    "Smart Accounts",
    "Prime Financial Advisors",
    "TrustTax Associates",
]

DOCUMENTS = [
    ("Form 16", "Income Proof", "ITR"),
    ("Bank Statement", "Banking", "ITR"),
    ("PAN Card", "Identity Proof", "ITR"),
    ("Aadhaar Card", "Identity Proof", "ITR"),
    ("Sales Invoices", "Business Records", "GST"),
    ("Purchase Invoices", "Business Records", "GST"),
    ("GSTR-1 Details", "GST Records", "GST"),
    ("GSTR-3B Details", "GST Records", "GST"),
]

FOLLOWUP_TEMPLATES = [
    "Dear {name}, please submit your pending {document} "
    "for the {filing_type} filing process. Thank you.",

    "Hello {name}, we are waiting for your {document}. "
    "Please share it at your earliest convenience.",

    "Dear {name}, your {document} is still pending. "
    "Submitting it will help us proceed with your filing.",

    "Hello {name}, this is a reminder to provide your "
    "{document} for your tax filing.",
]


# --------------------------------------------------
# OPTIONAL LLM INTEGRATION
# --------------------------------------------------

def call_llm(provider: str, prompt: str) -> str:
    """Call Gemini or Groq using their REST APIs."""

    if provider == "gemini":
        api_key = os.getenv("GOOGLE_API_KEY")

        if not api_key:
            raise ValueError("GOOGLE_API_KEY not configured")

        model = "gemini-3.5-flash-lite"

        url = (
            f"https://generativelanguage.googleapis.com/v1beta/"
            f"models/{model}:generateContent?key={api_key}"
        )

        payload = {
            "contents": [{
                "parts": [{"text": prompt}]
            }]
        }

    elif provider == "groq":
        api_key = os.getenv("GROQ_API_KEY")

        if not api_key:
            raise ValueError("GROQ_API_KEY not configured")

        model = "openai/gpt-oss-120b"

        url = "https://api.groq.com/openai/v1/chat/completions"

        payload = {
            "model": model,
            "messages": [
                {"role": "user", "content": prompt}
            ],
            "temperature": 0.7,
        }

    else:
        raise ValueError(f"Unsupported provider: {provider}")

    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            **(
                {"Authorization": f"Bearer {api_key}"}
                if provider == "groq"
                else {}
            ),
        },
        method="POST",
    )

    with urllib.request.urlopen(request, timeout=30) as response:
        result = json.loads(response.read().decode("utf-8"))

    if provider == "gemini":
        return result["candidates"][0]["content"]["parts"][0]["text"]

    return result["choices"][0]["message"]["content"]


def generate_message_templates():
    """Generate reusable follow-up templates with provider fallback."""

    prompt = """
    Create exactly 8 short, professional follow-up message templates
    for an Indian Chartered Accountant firm requesting pending
    ITR or GST documents from clients.

    Use these placeholders:
    {name}, {document}, {filing_type}

    Return ONLY a JSON array containing 8 strings.
    Do not include markdown or explanations.
    """

    configured_model = os.getenv(
        "LLM_MODEL", "google_genai:gemini-2.5-flash"
    )

    primary = (
        "groq" if configured_model.startswith("groq:")
        else "gemini"
    )

    providers = [primary, "groq" if primary == "gemini" else "gemini"]

    for provider in providers:
        try:
            print(f"Trying {provider.upper()} for message templates...")

            response = call_llm(provider, prompt)
            print(f"\n{provider.upper()} RAW RESPONSE:\n{response}\n")

            # Extract JSON array if the model includes extra text.
            match = re.search(r"\[[\s\S]*\]", response)

            if not match:
                raise ValueError("Invalid LLM response format")

            templates = json.loads(match.group())

            if (
                not isinstance(templates, list)
                or len(templates) != 8
                or not all(
                    isinstance(item, str)
                    and all(
                        placeholder in item
                        for placeholder in (
                            "{name}",
                            "{document}",
                            "{filing_type}",
                        )
                    )
                    for item in templates
                )
            ):
                raise ValueError("Invalid message templates")

            print(f"Message templates generated using {provider.upper()}.")
            return templates

        except Exception as exc:
            print(f"{provider.upper()} unavailable: {exc}")

    print("Using offline message templates.")
    return FOLLOWUP_TEMPLATES


# --------------------------------------------------
# DATA GENERATION
# --------------------------------------------------

def generate_data(rows: int = 200, seed: int = 42):

    Faker.seed(seed)
    random.seed(seed)

    fake = Faker("en_IN")
    DATA_DIR.mkdir(parents=True, exist_ok=True)

    # ---------------- FIRMS ----------------

    firms = []

    for i, firm_name in enumerate(FIRM_NAMES, 1):

        firms.append({
            "firm_id": f"F{i:03d}",
            "firm_name": firm_name,
            "city": CITIES[i - 1],
            "email": f"contact{i}@example.com",
        })

    # ---------------- USERS ----------------

    users = []

    roles = ["CA", "Assistant", "Admin"]

    for i in range(1, 16):

        firm = firms[(i - 1) // 3]

        users.append({
            "user_id": f"U{i:03d}",
            "firm_id": firm["firm_id"],
            "name": fake.name(),
            "role": roles[(i - 1) % 3],
            "email": f"user{i}@example.com",
        })

    # ---------------- CLIENTS ----------------

    clients = []

    for i in range(1, rows + 1):

        firm = random.choice(firms)

        clients.append({
            "client_id": f"C{i:04d}",
            "firm_id": firm["firm_id"],
            "name": fake.name(),
            "city": firm["city"],
            "client_type": random.choice(
                ["Individual", "Business"]
            ),
            "email": f"client{i}@example.com",
        })

    # ---------------- FILING REQUIREMENTS ----------------

    requirements = []

    requirement_counter = 1

    for client in clients:

        filing_type = random.choice(["ITR", "GST"])

        available_documents = [
            item for item in DOCUMENTS
            if item[2] == filing_type
        ]

        selected_documents = random.sample(
            available_documents, 3
        )

        for document_name, category, _ in selected_documents:

            status = random.choices(
                ["pending", "submitted", "verified"],
                weights=[35, 40, 25],
            )[0]

            requirements.append({
                "requirement_id": f"R{requirement_counter:04d}",
                "client_id": client["client_id"],
                "filing_type": filing_type,
                "financial_year": "2025-26",
                "document_name": document_name,
                "status": status,
            })

            requirement_counter += 1

    # ---------------- DOCUMENTS ----------------

    documents = []

    document_counter = 1

    for requirement in requirements:

        if requirement["status"] == "pending":
            continue

        if len(documents) >= rows * 2:
            continue

        documents.append({
            "document_id": f"D{document_counter:04d}",
            "client_id": requirement["client_id"],
            "requirement_id": requirement["requirement_id"],
            "file_name": (
                requirement["document_name"]
                .lower()
                .replace(" ", "_") + ".pdf"
            ),
            "document_type": requirement["document_name"],
            "upload_date": (
                date.today() -
                timedelta(days=random.randint(1, 60))
            ).isoformat(),
            "status": requirement["status"],
        })

        document_counter += 1

    # ---------------- FOLLOW-UPS ----------------

    templates = generate_message_templates()

    followups = []

    pending_requirements = [
        requirement
        for requirement in requirements
        if requirement["status"] == "pending"
    ]

    for i, requirement in enumerate(pending_requirements, 1):

        client = next(
            client for client in clients
            if client["client_id"] == requirement["client_id"]
        )

        message = random.choice(templates).format(
            name=client["name"],
            document=requirement["document_name"],
            filing_type=requirement["filing_type"],
        )

        followups.append({
            "followup_id": f"FU{i:04d}",
            "client_id": client["client_id"],
            "requirement_id": requirement["requirement_id"],
            "message": message,
            "scheduled_date": (
                date.today() +
                timedelta(days=random.randint(1, 7))
            ).isoformat(),
            "status": "pending",
        })
            # ---------------- APPROVALS ----------------

    approvals = []

    # Create a client lookup using client_id
    client_lookup = {
        client["client_id"]: client
        for client in clients
    }

    for i, followup in enumerate(followups, 1):

        # Find the client associated with this follow-up
        client = client_lookup[followup["client_id"]]

        # Select a user belonging to the same CA firm
        firm_users = [
            user for user in users
            if user["firm_id"] == client["firm_id"]
        ]

        user = random.choice(firm_users)

        # Generate approval status
        approval_status = random.choice(
            ["pending", "approved", "rejected"]
        )

        approvals.append({
            "approval_id": f"A{i:04d}",
            "user_id": user["user_id"],
            "followup_id": followup["followup_id"],
            "action_type": "send_message",
            "status": approval_status,
            "reviewed_at": (
                date.today().isoformat()
                if approval_status in ["approved", "rejected"]
                else None
            ),
        })
    # ---------------- SAVE DATA ----------------
    datasets = {
        "firms": firms,
        "users": users,
        "clients": clients,
        "filing_requirements": requirements,
        "documents": documents,
        "followups": followups,
        "approvals": approvals,
    }

    for filename, records in datasets.items():

        output_path = DATA_DIR / f"{filename}.json"

        output_path.write_text(
            json.dumps(
                records,
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

        print(f"Generated {len(records)} records: {output_path}")

    print("\nSynthetic data generation completed!")
    print(f"Clients generated: {len(clients)}")
    print(f"Requirements generated: {len(requirements)}")
    print(f"Documents generated: {len(documents)}")
    print(f"Follow-ups generated: {len(followups)}")
    print(f"Approvals generated: {len(approvals)}")


# --------------------------------------------------
# MAIN
# --------------------------------------------------

if __name__ == "__main__":

    parser = argparse.ArgumentParser(
        description="Generate synthetic CA firm data."
    )

    parser.add_argument(
        "--rows",
        type=int,
        default=200,
        help="Number of synthetic clients to generate.",
    )

    parser.add_argument(
        "--seed",
        type=int,
        default=42,
        help="Random seed for reproducible data.",
    )

    args = parser.parse_args()

    if args.rows < 1:
        parser.error("--rows must be greater than zero")

    generate_data(
        rows=args.rows,
        seed=args.seed,
    )