-- Supabase tables are not automatically accessible through PostgREST
-- merely because the service_role JWT is used. Explicit table privileges
-- are required in addition to RLS bypass behavior.

grant select, insert, update, delete
  on table public.firm_registration_requests
  to service_role;

grant select, insert, update, delete
  on table public.firms
  to service_role;

grant select, insert, update, delete
  on table public.ca_staff_memberships
  to service_role;

grant select, insert, update, delete
  on table public.platform_admins
  to service_role;

grant select, insert, update, delete
  on table public.uploaded_documents
  to service_role;
