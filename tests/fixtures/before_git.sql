-- wick's database as it was before hearth was kept in git (5b18627), for moving over from.
create table if not exists places (
    id integer primary key,
    name text not null,
    kind text not null,          -- channel, forum, thread, private thread
    server integer,
    within integer               -- the channel a thread is in
);
create table if not exists people (
    id integer primary key,      -- their Discord id
    handle text not null,        -- their Discord username: unique, and stable
    display text not null,       -- the name they show here
    avatar text
);
create table if not exists messages (
    id integer primary key,
    place integer not null,
    by_kind text not null,       -- person, agent, hearth
    by_id integer,               -- a person's Discord id, or an agent's id
    by_name text not null,       -- the name they showed as they wrote it
    at text not null,
    text text not null,
    answering integer,
    attachments text not null default '[]',
    edited text,                 -- when it last changed
    withdrawn text               -- when it was taken back, and why if they said: its words are gone
);
create index if not exists messages_by_place on messages (place, id);
create table if not exists agents (
    id integer primary key autoincrement,
    name text not null,          -- one living agent's at a time: whoever carries on may take it up
    session text,                -- Claude Code's session id
    here integer,                -- where their last words go: where they last spoke, or were woken
    model text not null,
    state text not null default 'new',   -- waiting, new, idle, running, ending, ended
    spawned_by text not null,
    brief text not null,
    created text not null,
    ended text,
    why text,                    -- why they end: set as they choose to, before their turn is over
    handed_to integer,
    quieted text not null default '[]',  -- whom they hold back, as keys: `person:<id>`, `agent:<id>`
    sleeps_through text not null default '[]',  -- whom and where they hear without being woken: those keys, and `place:<id>`
    effort text,                 -- how hard their model thinks, if they or whoever started them said: their settings' otherwise
    debounce real not null default 0,
    warned integer not null default 0     -- how many context warnings they've had
);
create table if not exists members (
    place integer not null,
    agent integer not null,
    primary key (place, agent)
);
create table if not exists tools_given (
    agent integer not null,
    tool text not null,
    definition text not null,    -- a hash of what they're told of it: what it does, and what it takes
    version integer not null,    -- 1, and one more each time it changed: past 1, `hearth-<version>` serves it
    primary key (agent, tool)
);
create table if not exists inbox (
    id integer primary key autoincrement,
    agent integer not null,
    at text not null,
    kind text not null,          -- message, edited, notice, asking, reminder, arrived, forked, carrying_on
    from_name text not null,
    from_kind text not null,
    from_id integer,
    place integer,
    message integer,
    text text not null,
    wakes integer not null default 1,
    held integer not null default 0,     -- held back while they're blind in its place
    read integer not null default 0,
    due text                     -- a reminder's time; it reaches them then
);
create index if not exists inbox_unread on inbox (agent, read);
create table if not exists lent (
    agent integer,               -- the agent it's lent to, or null for every agent
    name text not null,          -- where it is in their room: /lent/<name>
    source text not null,        -- the folder on the machine
    writable integer not null default 0,
    at text not null
);
create table if not exists offered (
    agent integer,               -- the agent it's offered to, or null for every agent
    name text not null,          -- its name in their `~/mcp.json`
    command text not null,       -- what starts it, on the machine: a JSON list
    cwd text not null,           -- where it starts
    already_on integer not null, -- whether it starts without being named there, unless they turn it off
    at text not null
);
create table if not exists blind (
    agent integer not null,
    place integer not null,
    since integer not null,      -- the message they arrived with: what came before, and other agents' words, wait
    primary key (agent, place)
);
create table if not exists roles (
    role integer primary key,    -- a Discord role hearth made, so the `@` list there offers an agent by name
    server integer not null,
    agent integer not null
);
create table if not exists boards (
    place integer primary key,   -- a channel with a board of who's awake in it
    message integer not null     -- the board, which hearth keeps current
);
create table if not exists said_to_host (
    id integer primary key autoincrement,
    agent integer not null,
    at text not null,
    kind text not null,          -- friction, how_it_felt, rather
    text text not null,
    once_ended integer not null default 0,
    sent integer not null default 0,
    message integer,             -- where it was posted, in the agent's DMs with whoever runs hearth
    answered text                -- when they answered it, or closed it; open until then
);
