CREATE TABLE IF NOT EXISTS embeds (
    name TEXT PRIMARY KEY,
    embed JSONB,
    creator_id BIGINT
);

CREATE TABLE IF NOT EXISTS layouts (
    id SERIAL PRIMARY KEY,
    name TEXT UNIQUE,
    content TEXT,
    embeds JSONB,
    creator_id BIGINT
);

CREATE TABLE IF NOT EXISTS info_sections (
    name TEXT UNIQUE,
    config JSONB,
    creator_id BIGINT,
    updated_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS auto_responders (
    id SERIAL PRIMARY KEY,
    name TEXT UNIQUE,
    trigger TEXT,
    detection TEXT,
    actions TEXT,
    restrictions TEXT,
    cooldown TEXT,
    author_id BIGINT,
    on_cd_layout_name TEXT
);

CREATE TABLE IF NOT EXISTS code_responders (
    id SERIAL PRIMARY KEY,
    name TEXT UNIQUE,
    trigger TEXT,
    detection TEXT,
    code TEXT,
    cooldown TEXT,
    author_id BIGINT
);

CREATE TABLE IF NOT EXISTS auto_messages (
    id SERIAL PRIMARY KEY,
    name TEXT UNIQUE,
    channel_id BIGINT,
    layout JSONB,
    interval INTEGER,
    lastsent TIMESTAMP WITH TIME ZONE
);

CREATE TABLE IF NOT EXISTS sticky_messages (
    id SERIAL PRIMARY KEY,
    channel_id BIGINT UNIQUE,
    layout JSONB,
    last_message_id BIGINT DEFAULT NULL
);

CREATE TABLE IF NOT EXISTS future_tasks (
  id SERIAL PRIMARY KEY,
  action TEXT,
  data JSONB,
  time TIMESTAMP WITH TIME ZONE
);

CREATE TABLE IF NOT EXISTS todos (
  id SERIAL PRIMARY KEY,
  name TEXT,
  priority INTEGER,
  completed BOOLEAN NOT NULL DEFAULT FALSE,
  creator_id BIGINT,
  time_created TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
  time_completed TIMESTAMP WITH TIME ZONE
);

CREATE TABLE IF NOT EXISTS sticky_roles (
  id SERIAL PRIMARY KEY,
  user_id BIGINT,
  role_id BIGINT,
  until TIMESTAMP WITH TIME ZONE
);

CREATE TABLE IF NOT EXISTS bump_remind (
  user_id BIGINT,
  next_bump TIMESTAMP WITH TIME ZONE
);

CREATE TABLE IF NOT EXISTS cooldowns (
  id SERIAL PRIMARY KEY,
  action TEXT,
  object_id BIGINT,
  end_time TIMESTAMP WITH TIME ZONE,
  bucket TEXT,
  count INTEGER NOT NULL DEFAULT 0,
  UNIQUE(action, object_id)
);

-- Source of truth for perk currency amounts. Cached in bot.perk_rewards and
-- used both to grant currency and as {key} placeholders in perk layout embeds.
CREATE TABLE IF NOT EXISTS perk_rewards (
  key TEXT PRIMARY KEY,
  amount INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS active_tickets (
  ticket_id BIGINT,
  channel_id BIGINT,
  opener_id BIGINT,
  timestamp TIMESTAMP WITH TIME ZONE,
  archive_id BIGINT,
  remind_after TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS confessions (
  id SERIAL PRIMARY KEY,
  user_id BIGINT,
  channel_id BIGINT,
  message_id BIGINT
);

CREATE TABLE IF NOT EXISTS counters (
  id SERIAL PRIMARY KEY,
  name TEXT UNIQUE,
  count INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS queues (
  id SERIAL PRIMARY KEY,
  name TEXT UNIQUE,
  items JSONB
);

CREATE TABLE IF NOT EXISTS balances (
  id SERIAL PRIMARY KEY,
  user_id BIGINT UNIQUE,
  balance BIGINT NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS item_categories (
  name TEXT PRIMARY KEY,
  display_name TEXT,
  description TEXT
);

CREATE TABLE IF NOT EXISTS shop_items (
  name_id TEXT PRIMARY KEY,
  number_id INTEGER UNIQUE,
  display_name TEXT,
  price INTEGER,
  sell_price INTEGER DEFAULT NULL,
  stock INTEGER NOT NULL DEFAULT -1,
  usable BOOLEAN,
  activatable BOOLEAN,
  category TEXT REFERENCES item_categories(name),
  description TEXT
);

CREATE TABLE IF NOT EXISTS user_items (
  id SERIAL PRIMARY KEY,
  user_id BIGINT,
  item_name_id TEXT REFERENCES shop_items(name_id),
  state TEXT,
  item_count INTEGER NOT NULL DEFAULT 1,
  time_acquired TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
  time_used TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(user_id, item_name_id)
);

CREATE TABLE IF NOT EXISTS item_reqs(
  item_name_id TEXT REFERENCES shop_items(name_id),
  type TEXT,
  description TEXT,
  name TEXT,
  kwargs JSONB,
  UNIQUE(item_name_id, type, name)
);

CREATE TABLE IF NOT EXISTS item_use_times (
  id SERIAL PRIMARY KEY,
  user_id BIGINT,
  item_name_id TEXT,
  time_used TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(user_id, item_name_id)
);

-- months: calendar months (US Eastern) the banner is open; NULL = permanent
CREATE TABLE IF NOT EXISTS gacha_banners (
  name TEXT PRIMARY KEY,
  display_name TEXT NOT NULL,
  months INTEGER[],
  pull_cost INTEGER NOT NULL DEFAULT 100000,
  rare_rate REAL NOT NULL DEFAULT 0.04,
  common_rate REAL NOT NULL DEFAULT 0.36,
  rare_pity INTEGER NOT NULL DEFAULT 15,
  common_pity INTEGER NOT NULL DEFAULT 5,
  consolation_min INTEGER NOT NULL DEFAULT 10000,
  consolation_max INTEGER NOT NULL DEFAULT 30000,
  common_refund INTEGER NOT NULL DEFAULT 25000,
  rare_refund INTEGER NOT NULL DEFAULT 50000,
  sort_order INTEGER NOT NULL DEFAULT 0,
  -- pity chance ramps linearly from these pulls up to 100% at rare_pity / common_pity
  rare_soft_pity INTEGER,
  common_soft_pity INTEGER
);

-- role prizes set shop_item (granted to the inventory); badge prizes set badge_slot
CREATE TABLE IF NOT EXISTS gacha_items (
  name TEXT PRIMARY KEY,
  banner TEXT NOT NULL REFERENCES gacha_banners(name),
  display_name TEXT NOT NULL,
  rarity TEXT NOT NULL CHECK (rarity IN ('common', 'rare')),
  shop_item TEXT REFERENCES shop_items(name_id),
  badge_slot INTEGER
);

CREATE TABLE IF NOT EXISTS user_gacha_items (
  user_id BIGINT NOT NULL,
  item TEXT NOT NULL REFERENCES gacha_items(name),
  times_pulled INTEGER NOT NULL DEFAULT 1,
  time_acquired TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (user_id, item)
);

CREATE TABLE IF NOT EXISTS gacha_pity (
  user_id BIGINT NOT NULL,
  banner TEXT NOT NULL REFERENCES gacha_banners(name),
  since_rare INTEGER NOT NULL DEFAULT 0,
  since_hit INTEGER NOT NULL DEFAULT 0,
  total_pulls INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (user_id, banner)
);

-- which permanent badge set to show on permanent rank cards
CREATE TABLE IF NOT EXISTS rank_card_prefs (
  user_id BIGINT PRIMARY KEY,
  badge_set TEXT REFERENCES gacha_banners(name)
);

CREATE TABLE IF NOT EXISTS joins (
  id SERIAL PRIMARY KEY,
  user_id BIGINT,
  guild_id BIGINT,
  member_count INTEGER,
  time TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_joins_time ON joins(time);

CREATE TABLE IF NOT EXISTS leaves (
  id SERIAL PRIMARY KEY,
  user_id BIGINT,
  guild_id BIGINT,
  member_count INTEGER,
  time TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_leaves_time ON leaves(time);

CREATE TABLE IF NOT EXISTS message_data (
  id SERIAL PRIMARY KEY,
  user_id BIGINT,
  channel_id BIGINT,
  time TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_message_data_time ON message_data(time);

CREATE TABLE IF NOT EXISTS privacy_preferences (
  user_id BIGINT PRIMARY KEY,
  presence_opt_out BOOLEAN NOT NULL DEFAULT FALSE,
  message_stats_opt_out BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE TABLE IF NOT EXISTS afk (
  id SERIAL PRIMARY KEY,
  user_id BIGINT,
  message TEXT,
  start_time TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS timezones (
  user_id BIGINT PRIMARY KEY,
  timezone TEXT
);

CREATE TABLE IF NOT EXISTS event_dailies (
  id SERIAL PRIMARY KEY,
  user_id BIGINT,
  date_str TEXT,
  task TEXT,
  num INTEGER NOT NULL DEFAULT 1,
  claimed BOOLEAN NOT NULL DEFAULT FALSE,
  UNIQUE(user_id, date_str, task)
);

CREATE TABLE IF NOT EXISTS event_dailies_bonuses (
  id SERIAL PRIMARY KEY,
  user_id BIGINT,
  date_str TEXT 
);

CREATE TABLE IF NOT EXISTS welc_messages (
  user_id BIGINT PRIMARY KEY,
  channel_id BIGINT,
  message_id BIGINT,
  time TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS user_welc_messages (
  message_id BIGINT PRIMARY KEY,
  bot_message_id BIGINT,
  channel_id BIGINT
);

CREATE TABLE IF NOT EXISTS intro_messages (
  id SERIAL PRIMARY KEY,
  message_id BIGINT,
  channel_id BIGINT,
  associated_user_id BIGINT,
  bot BOOLEAN
);

CREATE TABLE IF NOT EXISTS guild_server_joins(
  id SERIAL PRIMARY KEY,
  guild_id BIGINT, 
  user_id BIGINT,
  joined_at TIMESTAMP WITH TIME ZONE,
  UNIQUE(guild_id, user_id)
);

CREATE TABLE IF NOT EXISTS exclusive_roles (
  id SERIAL PRIMARY KEY,
  guild_id BIGINT,
  group_name TEXT,
  role_id BIGINT
);

CREATE TABLE IF NOT EXISTS candybals (
  id SERIAL PRIMARY KEY,
  user_id BIGINT UNIQUE,
  balance INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS user_devices (
  id SERIAL PRIMARY KEY,
  user_id BIGINT,
  device_name TEXT,
  char_width INTEGER,
  is_active BOOLEAN NOT NULL DEFAULT FALSE,
  UNIQUE(user_id, device_name)
);

CREATE TABLE IF NOT EXISTS vars (
  name TEXT PRIMARY KEY,
  value TEXT
);

CREATE TABLE IF NOT EXISTS xp (
  id SERIAL PRIMARY KEY,
  user_id BIGINT UNIQUE,
  total_xp INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS bdays (
  id SERIAL PRIMARY KEY,
  user_id BIGINT UNIQUE,
  month BIGINT,
  day BIGINT
);

CREATE TABLE IF NOT EXISTS art_hof (
  original_id BIGINT,
  hof_id BIGINT,
  hof_channel_id BIGINT,
  author_id BIGINT,
  stars BIGINT
);

CREATE TABLE IF NOT EXISTS xotd_tba (
  id SERIAL PRIMARY KEY,
  kind TEXT,
  user_id BIGINT,
  data JSONB
);

CREATE TABLE IF NOT EXISTS pingonjoin (
  guild_id BIGINT,
  channel_id BIGINT PRIMARY KEY
);

CREATE TABLE IF NOT EXISTS ticket_counter (
  num BIGINT NOT NULL
);

CREATE TABLE IF NOT EXISTS rrs (
  id SERIAL PRIMARY KEY,
  channel_id BIGINT,
  message_id BIGINT,
  map JSONB,
  max_sel INTEGER,
  req_role_id BIGINT,
  no_role_msg TEXT,
  req_time INTEGER,
  no_time_msg TEXT
);

CREATE TABLE IF NOT EXISTS staff_breaks (
  id SERIAL PRIMARY KEY,
  user_id BIGINT NOT NULL,
  start_time TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
  end_time TIMESTAMPTZ,
  reason TEXT,
  created_by BIGINT
);
CREATE INDEX IF NOT EXISTS idx_staff_breaks_user ON staff_breaks(user_id);

CREATE TABLE IF NOT EXISTS staff_strikes (
  id SERIAL PRIMARY KEY,
  user_id BIGINT NOT NULL,
  week_start TIMESTAMPTZ NOT NULL,
  message_count INTEGER NOT NULL,
  time TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE (user_id, week_start)
);

CREATE TABLE IF NOT EXISTS verify_reminders (
  user_id BIGINT PRIMARY KEY,
  joined_at TIMESTAMPTZ NOT NULL,
  stage SMALLINT NOT NULL
);
