-- Search by meaning. Every passage gets a vector of 384 numbers from the model
-- in app/embed.py, and passages with a similar meaning have similar vectors.
--
-- There is no index on the vectors on purpose. One document has at most about
-- 700 passages, so comparing them all is quick. An approximate index would look
-- at all workspaces first and could then miss passages of this one.

-- Needs a superuser, or a host that allows it to the owner, as Neon does.
create extension if not exists vector;

-- Null until the background job gets to it.
alter table chunks add column embedding vector(384);

-- The model only knows English. Other documents are searched by keyword.
alter table documents add column english boolean not null default false;

grant update (embedding) on chunks to docuask_app;
