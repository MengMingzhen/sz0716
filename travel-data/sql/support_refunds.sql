CREATE TABLE IF NOT EXISTS cs_refunds (
    refund_id BIGINT UNSIGNED PRIMARY KEY,
    user_id BIGINT UNSIGNED NOT NULL,
    request_key VARCHAR(191) NOT NULL,
    refund_type VARCHAR(16) NOT NULL,
    reason TEXT NOT NULL,
    deadline DATETIME NOT NULL,
    reviewed_at DATETIME NULL,
    reviewer_id BIGINT UNSIGNED NULL,
    review_reason TEXT NULL,
    UNIQUE KEY uq_cs_refund_request (user_id, request_key),
    KEY ix_cs_refund_due (reviewed_at, deadline),
    FOREIGN KEY (refund_id) REFERENCES refund_requests(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS cs_coupon_returns (
    usage_id BIGINT UNSIGNED PRIMARY KEY,
    returned_coupon_id BIGINT UNSIGNED NOT NULL UNIQUE,
    returned_at DATETIME NOT NULL,
    FOREIGN KEY (usage_id) REFERENCES order_coupon_usages(id),
    FOREIGN KEY (returned_coupon_id) REFERENCES user_coupons(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
