CREATE TABLE IF NOT EXISTS profiles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    profile_url TEXT UNIQUE NOT NULL,
    name TEXT,
    title TEXT,
    company TEXT,
    about TEXT,
    seniority_score INTEGER,
    relevance_score INTEGER,
    warm_signals TEXT,
    scraped_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS connection_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    profile_id INTEGER REFERENCES profiles(id),
    note TEXT,
    status TEXT DEFAULT 'pending',
    sent_at TIMESTAMP,
    dry_run INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    profile_id INTEGER REFERENCES profiles(id),
    body TEXT,
    status TEXT DEFAULT 'pending',
    sent_at TIMESTAMP,
    dry_run INTEGER DEFAULT 0
);
