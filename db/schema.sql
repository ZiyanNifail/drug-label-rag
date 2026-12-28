-- MedLabel database objects. Safe to run more than once.
-- Tables sit in schema "rag", which the Supabase REST API does not expose. The Worker reads through the
-- functions at the bottom with a publishable key; it cannot write, or read the tables directly.
create schema if not exists extensions;
create extension if not exists vector with schema extensions;
create schema if not exists rag;

do $$ begin create role rag_ingest nologin; exception when duplicate_object then null; end $$;
grant usage on schema rag, extensions to rag_ingest;

create table if not exists rag.drug_label_chunks (
  id text primary key,
  doc_id text not null,
  content text not null,
  metadata jsonb not null default '{}'::jsonb,
  content_hash text not null,
  -- Half precision: 2 bytes a dimension. No HNSW index: at this size an exact search is fast, never
  -- misses rows when filters are used, and needs no index memory.
  embedding extensions.halfvec(1024) not null,
  updated_at timestamptz not null default now()
);
create index if not exists drug_label_chunks_doc_idx on rag.drug_label_chunks (doc_id);
create index if not exists drug_label_chunks_meta_idx on rag.drug_label_chunks using gin (metadata jsonb_path_ops);

alter table rag.drug_label_chunks enable row level security;
drop policy if exists ingest_all on rag.drug_label_chunks;
create policy ingest_all on rag.drug_label_chunks to rag_ingest using (true) with check (true);
grant select, insert, update, delete on rag.drug_label_chunks to rag_ingest;

-- Finds the passages for one question, in one call. They come from
--   the drug chosen as a filter, if there is one;
--   otherwise every drug the question names, up to four, taking turns, so that "Can I take ibuprofen with
--   warfarin?" gets passages from both labels;
--   otherwise the whole index, with at most two passages from one drug.
-- Names are matched as whole words: the drug itself or one of its aliases (see app/sources.py).
create or replace function public.drug_label_chunks_search(
  query_embedding text, match_count int default 12, filter jsonb default '{}'::jsonb, question text default '')
returns table (id text, content text, metadata jsonb, score double precision)
language sql stable security definer set search_path = rag, extensions, pg_temp as $$
  with asked as materialized (
    -- Read once. Written inline, Postgres would parse the text again for every row.
    select query_embedding::halfvec(1024) as embedding
  ), drugs as (
    select distinct c.metadata->>'drug' as drug, c.metadata->'aliases' as aliases
    from rag.drug_label_chunks c where not filter ? 'drug'
  ), names as (
    select drug, drug as name from drugs union all select drug, jsonb_array_elements_text(aliases) from drugs
  ), mentions as (
    select drug, strpos(' ' || regexp_replace(lower(question), '[^a-z0-9]+', ' ', 'g') || ' ',
                        ' ' || regexp_replace(lower(name), '[^a-z0-9]+', ' ', 'g') || ' ') as position
    from names
  ), named as (
    select array(select drug from mentions where position > 0 group by drug order by min(position) limit 4) as drugs
  ), ranked as (
    select s.*, row_number() over (partition by s.drug order by s.distance) as place
    from (
      select c.id, c.metadata->>'drug' as drug, c.embedding <=> (select embedding from asked) as distance
      from rag.drug_label_chunks c, named
      where c.metadata @> filter and (named.drugs = '{}' or c.metadata->>'drug' = any (named.drugs))
    ) s
  )
  select c.id, c.content, c.metadata, 1 - r.distance as score
  from ranked r join rag.drug_label_chunks c on c.id = r.id, named
  where filter ? 'drug' or named.drugs <> '{}' or r.place <= 2
  order by case when named.drugs <> '{}' then r.place end, r.distance
  limit least(greatest(match_count, 1), 50)
$$;

create or replace function public.drug_label_chunks_facets()
returns jsonb language sql stable security definer set search_path = rag, pg_temp as $$
  select jsonb_build_object(
    'drug', (select coalesce(jsonb_agg(distinct metadata->>'drug'), '[]') from rag.drug_label_chunks where metadata ? 'drug'),
    'section', (select coalesce(jsonb_agg(distinct metadata->>'section'), '[]') from rag.drug_label_chunks where metadata ? 'section'))
$$;

create or replace function public.drug_label_chunks_stats()
returns jsonb language sql stable security definer set search_path = rag, pg_temp as $$
  select jsonb_build_object('chunks', count(*), 'documents', count(distinct doc_id), 'updated_at', max(updated_at))
  from rag.drug_label_chunks
$$;

do $$ declare f text; begin
  foreach f in array array['drug_label_chunks_search(text, int, jsonb, text)', 'drug_label_chunks_facets()', 'drug_label_chunks_stats()'] loop
    execute format('revoke all on function public.%s from public', f);
    execute format('grant execute on function public.%s to anon, authenticated, service_role', f);
  end loop;
end $$;

-- How many questions were asked today. This part is identical in all five RAG repos, which can share a database.
-- The Worker counts a question before it is answered. A day runs from midnight to midnight UTC, like the free
-- allowance of Workers AI. `visitor` is a keyed hash that changes every day, never an address; '' is the whole site.
create table if not exists rag.questions_asked (
  site text not null,
  day date not null,
  visitor text not null,
  asked int not null,
  primary key (site, day, visitor)
);
alter table rag.questions_asked enable row level security;

-- Counts one question and returns 'ok', or returns which limit is used up: 'visitor' or 'site'.
create or replace function public.rag_count_question(site text, visitor text, visitor_limit int, site_limit int)
returns text language plpgsql security definer set search_path = rag, pg_temp as $$
#variable_conflict use_column
declare
  today constant date := (now() at time zone 'utc')::date;
  total int;
begin
  if coalesce($1, '') = '' or coalesce($2, '') = '' then raise exception 'site and visitor are required'; end if;
  -- One statement each, so that questions sent at the same moment cannot slip past a limit together.
  insert into questions_asked as q values ($1, today, $2, 1)
    on conflict (site, day, visitor) do update set asked = q.asked + 1 where q.asked < $3;
  if not found then return 'visitor'; end if;
  insert into questions_asked as q values ($1, today, '', 1)
    on conflict (site, day, visitor) do update set asked = q.asked + 1 where q.asked < $4
    returning q.asked into total;
  if not found then return 'site'; end if;
  if total = 1 then delete from questions_asked q where q.site = $1 and q.day < today; end if;
  return 'ok';
end $$;
revoke all on function public.rag_count_question(text, text, int, int) from public;
grant execute on function public.rag_count_question(text, text, int, int) to anon, authenticated, service_role;
