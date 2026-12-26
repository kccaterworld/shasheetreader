-- Shared links (src/shasheetreader/web/shares.py): run once in the Supabase project's SQL editor.
--
-- The server reaches these with the project's secret key, which bypasses row level security.
-- Row level security is on with no policies, so the publishable key reaches nothing here.

create table if not exists public.shared_scores (
  id text primary key check (id ~ '^[A-Za-z0-9_-]{16}$'),
  title text not null,
  filename text not null,
  source text not null,                          -- pdf, video, musicxml or midi
  warnings jsonb not null default '[]'::jsonb,   -- what the sharer's player listed
  token_hash text not null,                      -- SHA-256 of the token that takes it down
  created_at timestamptz not null default now(),
  opened_at timestamptz not null default now()   -- removed SHARE_DAYS after this
);
create index if not exists shared_scores_opened_at on public.shared_scores (opened_at);

alter table public.shared_scores enable row level security;
revoke all on public.shared_scores from anon, authenticated;
grant select, insert, update, delete on public.shared_scores to service_role;

-- The scores themselves: compressed MusicXML, one file per link, private.
insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
values ('shared-scores', 'shared-scores', false, 8388608, array['application/gzip'])
on conflict (id) do nothing;
