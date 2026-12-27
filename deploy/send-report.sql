-- Limits for error reports from the page while no computer is on (deploy/send-report/index.ts):
-- run once in the Supabase project's SQL editor. The function asks public.claim_report_slot
-- before it sends each report, with the project's secret key; the publishable key can't call it.
--
-- The limits, for a function anyone can call:
--   - the same failure (its signature) once a day, as the server's reporter does; a user's own
--     report is never taken for someone else's;
--   - at most 20 reports an hour in all, so nobody can flood the inbox;
--   - at most 5 an hour from one visitor, so one visitor can't use up the 20.
-- Visitors are counted by a hash of their address, never the address, and the rows go after two
-- days.

create table if not exists public.page_reports (
  id bigint generated always as identity primary key,
  sent_at timestamptz not null default now(),
  signature text not null,
  kind text not null,          -- user, auto or crash
  visitor text not null        -- a hash of the visitor's address
);
create index if not exists page_reports_sent_at on public.page_reports (sent_at);

alter table public.page_reports enable row level security;
revoke all on public.page_reports from anon, authenticated;

-- "ok" when this report may go (and it is counted), else why not: duplicate, busy or too_many.
create or replace function public.claim_report_slot(sig text, kind text, visitor text)
returns text
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare
  per_hour constant int := 20;
  per_visitor_hour constant int := 5;
begin
  -- One claim at a time, so two at once can't both take the last slot.
  perform pg_advisory_xact_lock(hashtext('public.page_reports'));
  delete from public.page_reports r where r.sent_at < now() - interval '2 days';

  if claim_report_slot.kind <> 'user' and exists (
    select 1 from public.page_reports r
     where r.signature = claim_report_slot.sig and r.sent_at > now() - interval '24 hours'
  ) then
    return 'duplicate';
  end if;
  if (select count(*) from public.page_reports r where r.sent_at > now() - interval '1 hour')
     >= per_hour then
    return 'busy';
  end if;
  if (select count(*) from public.page_reports r
       where r.visitor = claim_report_slot.visitor and r.sent_at > now() - interval '1 hour')
     >= per_visitor_hour then
    return 'too_many';
  end if;

  insert into public.page_reports (signature, kind, visitor)
  values (claim_report_slot.sig, claim_report_slot.kind, claim_report_slot.visitor);
  return 'ok';
end;
$$;

revoke all on function public.claim_report_slot(text, text, text) from public, anon, authenticated;
grant execute on function public.claim_report_slot(text, text, text) to service_role;

notify pgrst, 'reload schema';
