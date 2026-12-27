-- "Ask for it to be switched on" (frontend/src/lib/switchon.ts): run once in the Supabase
-- project's SQL editor, after deploy/supabase.sql. The GitHub Pages page shows the button when no
-- computer that reads scores is on, and presses call public.ask_to_switch_on below.
--
-- The page reaches it with the project's publishable key, which is public by design. That key can
-- call this one function and nothing else: the function posts a fixed message to Discord at most
-- once every 15 minutes, whoever asks and however often, and the webhook's address stays in the
-- Vault, out of the page. Before running this, put the address in the Vault (once; to change it
-- later use Project Settings > Vault, or vault.update_secret):
--
--   select vault.create_secret('https://discord.com/api/webhooks/...', 'switch_on_webhook');
--
-- Optional: your Discord user id (Settings > Advanced > Developer Mode, then right-click your name
-- > Copy User ID), so the message mentions you and Discord notifies you whatever the channel's
-- notification settings are:
--
--   select vault.create_secret('123456789012345678', 'switch_on_discord_user');

-- pg_net sends the message from the database, after the request that asked commits.
create extension if not exists pg_net;

-- One row: when the owner was last asked.
create table if not exists public.switch_on_asks (
  only_row boolean primary key default true check (only_row),
  asked_at timestamptz not null default '-infinity'
);
insert into public.switch_on_asks default values on conflict do nothing;

alter table public.switch_on_asks enable row level security;
revoke all on public.switch_on_asks from anon, authenticated;

-- wanted: 'link' (a shared link is waiting) or 'upload' (someone wants to read a scan).
-- Returns {"sent": whether this call asked, "asked_ms": when the owner was last asked (Unix ms)}.
create or replace function public.ask_to_switch_on(wanted text default 'upload')
returns json
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare
  every constant interval := interval '15 minutes';
  claimed timestamptz;
  earlier timestamptz;
  hook text;
  who text;
  what text;
begin
  -- Claim the slot: only one of several presses at the same moment gets the row.
  update public.switch_on_asks set asked_at = now()
   where only_row and asked_at < now() - every
  returning asked_at into claimed;
  if claimed is null then
    select asked_at into earlier from public.switch_on_asks where only_row;
    return json_build_object('sent', false, 'asked_ms', floor(extract(epoch from earlier) * 1000)::bigint);
  end if;

  select decrypted_secret into hook from vault.decrypted_secrets where name = 'switch_on_webhook';
  if hook is null then
    -- Raising undoes the claim, so the next press tries again once the secret is there.
    raise exception 'switch_on_webhook is not in the Vault (see deploy/switch-on.sql)';
  end if;
  select decrypted_secret into who from vault.decrypted_secrets where name = 'switch_on_discord_user';
  who := nullif(btrim(coalesce(who, '')), '');
  if who !~ '^[0-9]{5,25}$' then
    who := null;
  end if;

  -- Fixed text only: nothing a visitor sends reaches the channel.
  what := case wanted
    when 'link' then 'A shared score is waiting: someone opened its link while the score reader is off.'
    else 'Someone on the score reader''s page would like it switched on, to read a scan or video.'
  end;
  perform net.http_post(
    url := hook,
    body := jsonb_build_object(
      'content', coalesce('<@' || who || '> ', '') || '**Switch on the score reader?** ' || what,
      'allowed_mentions', case when who is null then jsonb_build_object('parse', jsonb_build_array())
                               else jsonb_build_object('users', jsonb_build_array(who)) end
    ),
    -- Cloudflare, in front of Discord, refuses some clients that don't name themselves.
    headers := jsonb_build_object(
      'Content-Type', 'application/json',
      'User-Agent', 'shasheetreader (+https://github.com/kccaterworld/shasheetreader)'
    )
  );
  return json_build_object('sent', true, 'asked_ms', floor(extract(epoch from claimed) * 1000)::bigint);
end;
$$;

revoke all on function public.ask_to_switch_on(text) from public, anon, authenticated;
grant execute on function public.ask_to_switch_on(text) to anon;

-- Let the Data API see the new function now rather than at its next reload.
notify pgrst, 'reload schema';
