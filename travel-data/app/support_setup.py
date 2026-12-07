"""Install support tables in an existing business DB, or seed an empty demo DB."""
import argparse
import json
import os
import secrets

from .config import ROOT_DIR
from .database import db_cursor, fetch_one
from .support_auth import password_hash


def apply_sql(name):
    with db_cursor() as (_,cur):
        for statement in (ROOT_DIR / "sql" / name).read_text(encoding="utf-8").split(";"):
            if statement.strip():
                cur.execute(statement)


def seed_empty_database():
    if fetch_one("SELECT COUNT(*) AS n FROM information_schema.tables WHERE table_schema=DATABASE()")["n"]:
        raise SystemExit("当前数据库非空；仅全新空库可使用 --sample-data。已有旅游库请直接运行安装命令。")
    from generate.config import generation_profile
    from generate.main import run_acceptance, run_generators
    apply_sql("travel.sql")
    with generation_profile("smoke"):
        run_generators()
        run_acceptance()


def setup():
    for file in ("support.sql","support_refunds.sql","support_chat.sql","support_knowledge_versions.sql"):
        apply_sql(file)
    with db_cursor() as (_,cur):
        # Select customers with paid and refundable sample lines when available.
        cur.execute("""
            SELECT u.id FROM users u LEFT JOIN orders o ON o.user_id=u.id
            WHERE u.status_code<>'inactive' GROUP BY u.id
            ORDER BY SUM(CASE WHEN o.paid_amount>COALESCE(o.refunded_amount,0) THEN 1 ELSE 0 END) DESC,
                     COUNT(o.id) DESC,u.id LIMIT 2
        """)
        users = list(cur.fetchall())
        if not users:
            raise SystemExit("库内没有可登录的旅客。请先载入业务样本。")
        accounts = [("traveler","traveler",users[0]["id"]),("staff","staff",None),
                    ("staff2","staff",None),("operator","ops",None)]
        if len(users)>1:
            accounts.append(("traveler2","traveler",users[1]["id"]))
        created = []
        for name, role, uid in accounts:
            cur.execute("SELECT id FROM cs_accounts WHERE username=%s",(name,))
            if cur.fetchone():
                continue
            password = os.getenv("SUPPORT_DEMO_PASSWORD") or secrets.token_urlsafe(15)
            cur.execute("INSERT INTO cs_accounts(username,password_hash,role,user_id) VALUES (%s,%s,%s,%s)",
                        (name,password_hash(password),role,uid))
            created.append((name,password))
        cur.execute("SELECT id FROM cs_flows LIMIT 1")
        if not cur.fetchone():
            steps = [{"key":"invoice_title","label":"发票抬头"},{"key":"email","label":"收票邮箱"}]
            cur.execute("INSERT INTO cs_flows(title,trigger_text,fields,kind,published) VALUES(%s,%s,%s,'invoice',1)",
                        ("发票申请","发票",json.dumps(steps,ensure_ascii=False)))
        cur.execute("SELECT id FROM cs_knowledge LIMIT 1")
        if not cur.fetchone():
            cur.executemany("INSERT INTO cs_knowledge(kind,title,body,source,intent,published) VALUES(%s,%s,%s,%s,%s,1)",[
                ("faq","退款要等多久？","退款申请创建后由客服审核，超过 48 小时仍未审核将升级人工优先处理，不会自动批准。","平台售后规则 · 审核时限","退款审核时间"),
                ("faq","退款后优惠券什么时候退还？","整笔订单所有明细的实付均退款成功后，订单券返还一次。返还时已过期的券失效。","平台售后规则 · 优惠券","退款退券"),
                ("guide","如何查看工单进度和留言？","登录后打开我的工单，选择对应工单查看答复。消息旁单勾表示已发送，双勾表示对方已读。","平台使用指南 · 工单留言","工单进度"),
            ])
    for name,password in created:
        if os.getenv("SUPPORT_DEMO_PASSWORD"):
            print(f"已创建账号 {name}")
        else:
            print(f"新账号 {name}，初始密码 {password}")
    print("客服表和预置内容已就绪。已有账号及密码保留。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sample-data",action="store_true",help="仅在空库初始化旅游样本")
    if parser.parse_args().sample_data:
        seed_empty_database()
    setup()
