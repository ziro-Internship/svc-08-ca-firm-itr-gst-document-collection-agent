alter table public.firm_registration_requests
  drop constraint if exists firm_registration_requests_status_check;

alter table public.firm_registration_requests
  add constraint firm_registration_requests_status_check
  check (status in ('pending', 'approving', 'approved', 'rejected'));
