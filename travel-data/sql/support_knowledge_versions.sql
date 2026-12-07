CREATE TABLE IF NOT EXISTS cs_knowledge_meta (
    knowledge_id BIGINT UNSIGNED PRIMARY KEY,
    version INT UNSIGNED NOT NULL DEFAULT 1,
    valid_from DATETIME NULL,
    valid_until DATETIME NULL,
    FOREIGN KEY (knowledge_id) REFERENCES cs_knowledge(id)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS cs_knowledge_versions (
    id BIGINT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
    knowledge_id BIGINT UNSIGNED NOT NULL,
    version INT UNSIGNED NOT NULL,
    snapshot JSON NOT NULL,
    changed_by BIGINT UNSIGNED NOT NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY knowledge_version (knowledge_id,version),
    FOREIGN KEY (knowledge_id) REFERENCES cs_knowledge(id),
    FOREIGN KEY (changed_by) REFERENCES cs_accounts(id)
) ENGINE=InnoDB;
