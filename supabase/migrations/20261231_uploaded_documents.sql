create table if not exists public.uploaded_documents (
  id uuid primary key default gen_random_uuid(),
  firm_id text not null,
  client_id text not null,
  category text not null check (category in ('ITR', 'GST', 'Other')),
  original_filename text not null,
  storage_path text not null unique,
  bucket text not null,
  content_type text not null,
  size_bytes bigint not null check (size_bytes >= 0),
  uploaded_at timestamptz not null default now()
);

create index if not exists uploaded_documents_firm_client_idx
  on public.uploaded_documents (firm_id, client_id, uploaded_at desc);

alter table public.uploaded_documents enable row level security;
