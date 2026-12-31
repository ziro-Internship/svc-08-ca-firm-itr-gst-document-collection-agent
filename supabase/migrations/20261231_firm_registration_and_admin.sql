create table if not exists public.firms (
  firm_id text primary key,
  firm_name text not null,
  city text not null,
  state text not null,
  registration_number text not null unique,
  website text,
  created_at timestamptz not null default now()
);

create table if not exists public.platform_admins (
  auth_user_id uuid primary key references auth.users(id) on delete cascade,
  email text not null unique,
  name text not null,
  status text not null default 'active'
    check (status in ('active', 'inactive')),
  created_at timestamptz not null default now()
);

create table if not exists public.firm_registration_requests (
  id uuid primary key default gen_random_uuid(),
  ca_name text not null,
  email text not null,
  phone text not null,
  firm_name text not null,
  city text not null,
  state text not null,
  registration_number text not null,
  website text,
  status text not null default 'pending'
    check (status in ('pending', 'approved', 'rejected')),
  submitted_at timestamptz not null default now(),
  reviewed_at timestamptz,
  reviewed_by uuid,
  admin_notes text,
  provisioning_firm_id text,
  auth_user_id uuid,
  provisioning_state text not null default 'not_started'
    check (provisioning_state in (
      'not_started',
      'firm_created',
      'invite_failed',
      'invited',
      'membership_failed',
      'completed'
    )),
  invite_sent_at timestamptz,
  invite_error text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create unique index if not exists firm_registration_email_idx
  on public.firm_registration_requests (lower(email));
create unique index if not exists firm_registration_number_idx
  on public.firm_registration_requests (upper(registration_number));

alter table public.firms enable row level security;
alter table public.platform_admins enable row level security;
alter table public.firm_registration_requests enable row level security;

drop policy if exists "platform_admin_select_own"
  on public.platform_admins;
create policy "platform_admin_select_own"
  on public.platform_admins
  for select
  to authenticated
  using (auth.uid() = auth_user_id and status = 'active');

-- No public or authenticated policies are added for
-- firm_registration_requests. FastAPI service-role operations are the
-- only supported access path.
