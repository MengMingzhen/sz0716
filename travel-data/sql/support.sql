CREATE TABLE IF NOT EXISTS cs_accounts (
    id BIGINT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
    username VARCHAR(64) NOT NULL UNIQUE,
    password_hash VARCHAR(200) NOT NULL,
    role ENUM('traveler','staff','ops') NOT NULL,
    user_id BIGINT UNSIGNED UNIQUE,
    FOREIGN KEY (user_id) REFERENCES users(id)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS cs_logins (
    token_hash CHAR(64) PRIMARY KEY,
    account_id BIGINT UNSIGNED NOT NULL,
    expires_at DATETIME NOT NULL,
    FOREIGN KEY (account_id) REFERENCES cs_accounts(id)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS cs_tickets (
    id BIGINT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
    user_id BIGINT UNSIGNED NOT NULL,
    staff_id BIGINT UNSIGNED,
    kind VARCHAR(24) NOT NULL,
    title VARCHAR(200) NOT NULL,
    description TEXT NOT NULL,
    order_id BIGINT UNSIGNED,
    context JSON NOT NULL,
    request_key VARCHAR(160) NOT NULL,
    refund_id BIGINT UNSIGNED UNIQUE,
    status ENUM('open','claimed','closed') NOT NULL DEFAULT 'open',
    created_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6),
    updated_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
    UNIQUE KEY cs_ticket_retry(user_id, request_key),
    KEY cs_queue(status,staff_id,updated_at),
    FOREIGN KEY(staff_id) REFERENCES cs_accounts(id),
    FOREIGN KEY(user_id) REFERENCES users(id),
    FOREIGN KEY(order_id) REFERENCES orders(id),
    FOREIGN KEY(refund_id) REFERENCES refund_requests(id)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS cs_messages (
    id BIGINT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
    ticket_id BIGINT UNSIGNED NOT NULL,
    sender_id BIGINT UNSIGNED NOT NULL,
    body TEXT NOT NULL,
    request_key VARCHAR(120) NOT NULL,
    created_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6),
    read_at DATETIME(6),
    UNIQUE KEY cs_message_retry(ticket_id,sender_id,request_key),
    KEY cs_unread(ticket_id,read_at),
    FOREIGN KEY(ticket_id) REFERENCES cs_tickets(id),
    FOREIGN KEY(sender_id) REFERENCES cs_accounts(id)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS cs_audit (
    id BIGINT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
    ticket_id BIGINT UNSIGNED NOT NULL,
    account_id BIGINT UNSIGNED,
    action VARCHAR(64) NOT NULL,
    detail TEXT NOT NULL,
    created_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6),
    KEY cs_ticket_audit(ticket_id,id),
    FOREIGN KEY(ticket_id) REFERENCES cs_tickets(id)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS cs_knowledge (
    id BIGINT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
    kind ENUM('faq','guide') NOT NULL,
    title VARCHAR(200) NOT NULL,
    body TEXT NOT NULL,
    source VARCHAR(255) NOT NULL,
    intent VARCHAR(100) NOT NULL DEFAULT '',
    product_type VARCHAR(40),
    product_id BIGINT UNSIGNED,
    published BOOLEAN NOT NULL DEFAULT 0,
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS cs_gaps (
    id BIGINT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
    query VARCHAR(500) NOT NULL,
    hits INT NOT NULL DEFAULT 1,
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY cs_gap_query(query)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS cs_flows (
    id BIGINT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
    title VARCHAR(160) NOT NULL,
    trigger_text VARCHAR(200) NOT NULL,
    fields JSON NOT NULL,
    kind ENUM('invoice','service','complaint') NOT NULL,
    published BOOLEAN NOT NULL DEFAULT 0
) ENGINE=InnoDB;
