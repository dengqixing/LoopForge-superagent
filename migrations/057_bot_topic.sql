-- Manual upgrade only, for databases without automatic migration
ALTER TABLE bot_conversations ADD COLUMN topic_root VARCHAR(255) NULL;
