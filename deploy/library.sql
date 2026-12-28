-- The chorus library (deploy/library/index.ts): run in the Supabase project's SQL editor, after
-- deploy/supabase.sql. Safe to run again: run it again after an update that changes it.
--
-- Every score read on the page is kept here, as compressed MusicXML, for anyone using the page to
-- open again. Only the library function reaches it, with the project's secret key, which
-- bypasses row level security. Row level security is on with no policies, so the publishable key
-- reaches nothing here.

create table if not exists public.library_scores (
  id text primary key check (id ~ '^[A-Za-z0-9_-]{16}$'),
  title text not null check (char_length(title) between 1 and 300),
  filename text not null check (char_length(filename) between 1 and 200),
  source text not null check (source in ('pdf', 'video', 'musicxml', 'midi')),
  digest text not null check (digest ~ '^[0-9a-f]{64}$'),  -- SHA-256 of the score as read (the owner may read it again)
  bytes integer not null check (bytes > 0),                 -- the stored score, compressed
  corrected boolean not null default false,                 -- saved from the editor since
  tags text[] not null default '{}',                        -- the owner's; anyone else asks
  composer text not null default '' check (char_length(composer) <= 200),
  arranger text not null default '' check (char_length(arranger) <= 200),
  quality text not null default '' check (quality in ('', 'digital', 'good', 'fair', 'poor')),
  quality_note text not null default '' check (char_length(quality_note) <= 300),
  added_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);
-- The same score read again is found by its digest, and kept once.
create index if not exists library_scores_digest on public.library_scores (digest);
create index if not exists library_scores_added_at on public.library_scores (added_at);
-- For a library made before tags.
alter table public.library_scores add column if not exists tags text[] not null default '{}';
-- For a library made before composers and arrangers were kept: blank until someone fills them in.
alter table public.library_scores add column if not exists composer text not null default '' check (char_length(composer) <= 200);
alter table public.library_scores add column if not exists arranger text not null default '' check (char_length(arranger) <= 200);
-- For a library made before scores were rated: how well each was likely read, blank until rated.
alter table public.library_scores add column if not exists quality text not null default '' check (quality in ('', 'digital', 'good', 'fair', 'poor'));
alter table public.library_scores add column if not exists quality_note text not null default '' check (char_length(quality_note) <= 300);

alter table public.library_scores enable row level security;
revoke all on public.library_scores from anon, authenticated;
grant select, insert, update, delete on public.library_scores to service_role;

-- Tags people asked to add or remove, for the owner to approve or dismiss. The note is the reason.
create table if not exists public.library_tag_requests (
  id bigint generated always as identity primary key,
  score_id text not null references public.library_scores (id) on delete cascade,
  kind text not null default 'remove' check (kind in ('add', 'remove')),
  tag text not null check (char_length(tag) between 1 and 40),
  note text not null default '' check (char_length(note) <= 300),
  visitor text not null,                                    -- a hash of their address, to limit
  requested_at timestamptz not null default now()
);
alter table public.library_tag_requests add column if not exists kind text not null default 'remove';
alter table public.library_tag_requests drop constraint if exists library_tag_requests_kind_check;
alter table public.library_tag_requests add constraint library_tag_requests_kind_check check (kind in ('add', 'remove'));
create index if not exists library_tag_requests_requested_at on public.library_tag_requests (requested_at);

alter table public.library_tag_requests enable row level security;
revoke all on public.library_tag_requests from anon, authenticated;
grant select, insert, update, delete on public.library_tag_requests to service_role;

-- Changes to scores by anyone but the owner, waiting for the owner to accept or reject them:
-- corrections (the corrected score kept aside in the bucket, under pending/), new details (a
-- title, composer or arranger: null where unchanged, kind 'rename'), or removing the score.
create table if not exists public.library_changes (
  id bigint generated always as identity primary key,
  score_id text not null references public.library_scores (id) on delete cascade,
  kind text not null check (kind in ('correct', 'rename', 'remove')),
  title text check (title is null or char_length(title) between 1 and 300),  -- for a rename
  reason text not null default '' check (char_length(reason) <= 300),       -- for a removal
  bytes integer check (bytes is null or bytes > 0),                          -- for corrections
  visitor text not null,                                    -- a hash of their address, to limit
  requested_at timestamptz not null default now()
);
alter table public.library_changes add column if not exists composer text check (composer is null or char_length(composer) <= 200);
alter table public.library_changes add column if not exists arranger text check (arranger is null or char_length(arranger) <= 200);
create index if not exists library_changes_requested_at on public.library_changes (requested_at);
create index if not exists library_changes_score_id on public.library_changes (score_id);

alter table public.library_changes enable row level security;
revoke all on public.library_changes from anon, authenticated;
grant select, insert, update, delete on public.library_changes to service_role;

-- The scores themselves: one file per score, private.
insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
values ('library-scores', 'library-scores', false, 8388608, array['application/gzip'])
on conflict (id) do nothing;
