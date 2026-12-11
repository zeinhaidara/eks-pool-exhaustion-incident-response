create table items (
  id         bigserial primary key,
  key        text not null,
  enrichment jsonb,
  status     text not null,
  created_at timestamptz not null default now()
);
create index items_key_idx on items (key);
