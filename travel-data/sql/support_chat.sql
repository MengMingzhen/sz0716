CREATE TABLE IF NOT EXISTS support_chat_sessions (
    id BIGINT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
    user_id BIGINT UNSIGNED NOT NULL,
    title VARCHAR(120) NOT NULL,
    state JSON NOT NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    INDEX ix_support_chat_user(user_id,updated_at),
    FOREIGN KEY (user_id) REFERENCES users(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS support_chat_turns (
    id BIGINT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
    session_id BIGINT UNSIGNED NOT NULL,
    request_key VARCHAR(120) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    request_hash CHAR(64) NOT NULL,
    trace_id CHAR(32) NOT NULL UNIQUE,
    message JSON NOT NULL,
    draft JSON NOT NULL,
    response JSON,
    trace JSON NOT NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    UNIQUE KEY uq_support_chat_turn(session_id,request_key),
    FOREIGN KEY (session_id) REFERENCES support_chat_sessions(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
