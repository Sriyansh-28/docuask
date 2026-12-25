-- Private workspaces. Runs as the owner of the tables, never as the app.
--
-- Every table has row-level security. The app names its workspace at the start
-- of each transaction, and Postgres then hides every other row, even from a
-- query that forgets to filter.
--
-- nullif: once a transaction has used the setting, Postgres resets it to '' and
-- not to null, and '' is not a valid uuid. Null matches no row at all.

create function current_workspace() returns uuid
    language sql stable
    return nullif(current_setting('app.workspace_id', true), '')::uuid;

create table workspaces (
    id           uuid primary key,
    created_at   timestamptz not null default now(),
    expires_at   timestamptz not null default now() + interval '24 hours',
    -- Counters instead of counting rows: deleting a document must not give a
    -- visitor new questions. Updating them also makes parallel requests wait.
    uploads      integer not null default 0,
    questions    integer not null default 0,
    stored_chars bigint  not null default 0 check (stored_chars >= 0)
);
create index on workspaces (expires_at);

create table documents (
    id           uuid primary key default gen_random_uuid(),
    workspace_id uuid not null references workspaces on delete cascade,
    filename     text,
    num_chars    integer not null,
    num_chunks   integer not null,
    created_at   timestamptz not null default now(),
    unique (workspace_id, id)
);

create table chunks (
    document_id  uuid not null,
    workspace_id uuid not null,
    position     integer not null,    -- 0 is the first passage of the document
    first_page   integer,             -- null for pasted text
    last_page    integer,
    start_char   integer not null,    -- in the text with its white space tidied up
    end_char     integer not null,
    text         text not null,
    primary key (document_id, position),
    -- Both columns, because foreign keys ignore row-level security. With the
    -- document alone, a chunk could be attached to somebody else's document.
    foreign key (workspace_id, document_id) references documents (workspace_id, id)
        on delete cascade
);
create index on chunks (workspace_id, document_id);

create table interactions (
    id           uuid primary key default gen_random_uuid(),
    workspace_id uuid not null,
    document_id  uuid not null,
    question     text not null,
    answer       text not null,
    latency_ms   integer not null,
    feedback     text check (feedback in ('up', 'down')),
    created_at   timestamptz not null default now(),
    foreign key (workspace_id, document_id) references documents (workspace_id, id)
        on delete cascade
);
create index on interactions (workspace_id, document_id);

-- "force" applies the rules to the owner of the tables too.
alter table workspaces enable row level security;
alter table workspaces force row level security;
alter table documents enable row level security;
alter table documents force row level security;
alter table chunks enable row level security;
alter table chunks force row level security;
alter table interactions enable row level security;
alter table interactions force row level security;

create policy own_row on workspaces for select using (id = current_workspace());
create policy own_row_insert on workspaces for insert with check (id = current_workspace());
create policy own_row_update on workspaces for update
    using (id = current_workspace()) with check (id = current_workspace());
-- The cleanup. It may delete any expired workspace but can't see one, because
-- there is no matching rule for select.
create policy expired on workspaces for delete using (expires_at < now());

create policy own_rows on documents
    using (workspace_id = current_workspace()) with check (workspace_id = current_workspace());
create policy own_rows on chunks
    using (workspace_id = current_workspace()) with check (workspace_id = current_workspace());
create policy own_rows on interactions
    using (workspace_id = current_workspace()) with check (workspace_id = current_workspace());

-- Only what the app does. No truncate: that ignores row-level security. No
-- update of expires_at: a workspace can't extend its own life.
grant select, insert, delete on documents, chunks to docuask_app;
grant select, insert on interactions to docuask_app;
grant update (feedback) on interactions to docuask_app;
grant select, delete on workspaces to docuask_app;
grant insert (id) on workspaces to docuask_app;
grant update (uploads, questions, stored_chars) on workspaces to docuask_app;
