create table if not exists public.ca_staff_memberships (
  auth_user_id uuid primary key references auth.users(id) on delete cascade,
  name text not null,
  email text not null unique,
  firm_id text not null,
  role text not null check (role in ('Firm Admin', 'CA', 'CA Staff')),
  status text not null default 'active'
    check (status in ('active', 'inactive')),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create index if not exists ca_staff_memberships_firm_idx
  on public.ca_staff_memberships (firm_id, status);

alter table public.ca_staff_memberships enable row level security;

drop policy if exists "staff_select_own_membership"
  on public.ca_staff_memberships;

create policy "staff_select_own_membership"
  on public.ca_staff_memberships
  for select
  to authenticated
  using (
    auth.uid() = auth_user_id
    and status = 'active'
  );
