# Copyright (c) 2025 SenseTime. All Rights Reserved.
# Author: LazyLLM Team,  https://github.com/LazyAGI/LazyLLM
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""团队用户批量导入单测(设计文档 docs/user-import-and-offline-status-design.md 第一部分)。

不连库:查询与服务在模块层面 monkeypatch;模板/解析用真实 xlsx 字节流。
"""

import io

import pytest

from libs.password_policy import PASSWORD_RULE_MESSAGE, validate_password
from parts.workspace import user_import


# ---------- 密码策略 ----------

class TestPasswordPolicy:
    def test_valid(self):
        assert validate_password("Abcdef12!@") is True

    def test_too_short(self):
        assert validate_password("Ab1!") is False

    def test_too_long(self):
        assert validate_password("A" * 29 + "1!") is False

    def test_missing_lower(self):
        assert validate_password("ABCDEF12!@") is False

    def test_missing_upper(self):
        assert validate_password("abcdef12!@") is False

    def test_missing_digit(self):
        assert validate_password("Abcdefgh!@") is False

    def test_missing_special(self):
        assert validate_password("Abcdefg1") is False

    def test_contains_hyphen(self):
        assert validate_password("Abcdef-12!") is False

    def test_non_string(self):
        assert validate_password(None) is False
        assert validate_password(12345678) is False

    def test_message(self):
        assert "8-30" in PASSWORD_RULE_MESSAGE


# ---------- 模板生成与解析 ----------

def test_generate_template_parse_roundtrip():
    content = user_import.generate_template()
    with pytest.raises(ValueError, match="无数据行"):
        user_import.parse_import_file(content)  # 模板只有说明与表头,无数据行


def test_generate_template_default_has_no_role_column():
    """用户管理页模板(默认):4 列,不含角色列。"""
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(user_import.generate_template(include_role=False)))
    ws = wb.active
    headers = [ws.cell(row=3, column=c).value for c in range(1, 6)]
    assert headers[:4] == ["用户名", "初始密码", "邮箱", "手机号"]
    assert headers[4] is None  # 无第 5 列
    assert "不加入任何团队" in ws["A1"].value


def test_generate_template_team_variant_has_role_column():
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(user_import.generate_template(include_role=True)))
    ws = wb.active
    headers = [ws.cell(row=3, column=c).value for c in range(1, 6)]
    assert headers == ["用户名", "初始密码", "邮箱", "手机号", "角色"]


def test_parse_requires_headers():
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.append(["name", "pwd"])
    ws.append(["u1", "p1"])
    buf = io.BytesIO()
    wb.save(buf)
    with pytest.raises(ValueError, match="表头"):
        user_import.parse_import_file(buf.getvalue())


def test_parse_rows_and_numeric_phone():
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.append(["角色", "手机号", "用户名", "初始密码", "邮箱"])  # 乱序表头
    ws.append(["普通成员", 13800001234, "u1", "Abcdef12!@", "a@b.com"])
    ws.append([None, None, "u2", "Xy123456#$", None])
    ws.append([None, None, None, None, None])  # 空行跳过
    buf = io.BytesIO()
    wb.save(buf)
    rows = user_import.parse_import_file(buf.getvalue())
    assert [r["username"] for r in rows] == ["u1", "u2"]
    assert rows[0]["phone"] == "13800001234"  # 数字单元格还原文本
    assert rows[0]["role"] == "普通成员"
    assert rows[0]["row"] == 2  # 表头在第 1 行,数据从第 2 行


def test_parse_rejects_over_limit(monkeypatch):
    from openpyxl import Workbook

    monkeypatch.setattr(user_import, "MAX_IMPORT_ROWS", 2)
    wb = Workbook()
    ws = wb.active
    ws.append(["用户名", "初始密码"])
    ws.append(["u1", "Abcdef12!@"])
    ws.append(["u2", "Xy123456#$"])
    ws.append(["u3", "Zz987654!!"])
    buf = io.BytesIO()
    wb.save(buf)
    with pytest.raises(ValueError, match="1000"):
        user_import.parse_import_file(buf.getvalue())


# ---------- 导入逻辑(查询与服务 mock) ----------

class FakeQuery:
    def __init__(self, rows):
        self._rows = rows

    def filter(self, *a, **kw):
        return self

    def filter_by(self, **kw):
        return self

    def first(self):
        return self._rows[0] if self._rows else None


@pytest.fixture
def patched_env(monkeypatch):
    """构造最小可用的导入环境:mock 查询与外部服务,记录调用。"""
    calls = {"create": [], "private": [], "join": []}

    accounts_by_name = {
        # 预置"已存在且在团队中"的账号(get_tenant_accounts mock 返回它)
        "exist_user": SimpleObj(id="id-exist", name="exist_user", email="", phone=""),
    }
    monkeypatch.setattr(
        user_import.Account, "query",
        SimpleQuery(accounts_by_name),
    )
    monkeypatch.setattr(
        user_import.AccountService, "create_account",
        lambda name, email, phone, password: accounts_by_name.setdefault(
            name, SimpleObj(id=f"id-{name}", name=name, email=email, phone=phone)
        ),
    )
    monkeypatch.setattr(
        user_import.TenantService, "create_private_tenant",
        lambda account: calls["private"].append(account.id),
    )
    monkeypatch.setattr(
        user_import.TenantService, "update_tenant_member",
        lambda tid, aid, role: calls["join"].append((tid, aid, role)) or True,
    )
    monkeypatch.setattr(
        user_import.TenantService, "get_tenant_accounts",
        lambda tid, filters=None: [
            {"id": "id-exist", "name": "exist_user", "role": "normal"}
        ],
    )
    return SimpleObj(
        calls=calls,
        accounts=accounts_by_name,
        tenant=SimpleObj(id="t-1", name="测试团队"),
        super_op=SimpleObj(id="op-1", is_super=True),
        admin_op=SimpleObj(id="op-2", is_super=False),
    )


class SimpleObj:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class SimpleQuery:
    """按需支持 name/email/phone 的 first() 查询模拟。"""

    def __init__(self, accounts_by_name):
        self._accounts = accounts_by_name
        self._field = None
        self._exclude_name = None

    def filter_by(self, **kw):
        name = kw.get("name")
        return FilterResult([a for a in self._accounts.values() if a.name == name])

    def filter(self, *conds):
        # 邮箱/手机号占用检查:返回剩余集合上的查询(简化:无既有数据即通过)
        return FilterResult([])


class FilterResult:
    def __init__(self, rows):
        self._rows = rows

    def first(self):
        return self._rows[0] if self._rows else None


def row(**kw):
    base = {"row": 2, "username": "", "password": "", "email": "", "phone": "", "role": ""}
    base.update(kw)
    return base


def test_import_creates_new_user(patched_env):
    env = patched_env
    result = user_import.import_users(
        [row(username="new1", password="Abcdef12!@")], env.tenant, env.super_op
    )
    assert result["created"] == 1 and result["failed"] == 0
    assert env.calls["join"] and env.calls["private"]
    # 角色:未填默认 normal
    assert env.calls["join"][0][2] == "normal"


def test_import_without_tenant_creates_accounts_only(patched_env):
    """平台用户管理页用法:不带 tenant_id,仅创建账号,角色列忽略。"""
    env = patched_env
    result = user_import.import_users(
        [row(username="plat1", password="Abcdef12!@", role="管理员")],
        None, env.admin_op,
    )
    assert result["created"] == 1 and result["failed"] == 0
    assert env.calls["join"] == []  # 不绑团队
    assert env.calls["private"]     # 个人空间仍创建


def test_import_without_tenant_existing_user_skips(patched_env):
    env = patched_env
    env.accounts["been1"] = SimpleObj(id="id-been1", name="been1", email="", phone="")
    result = user_import.import_users([row(username="been1")], None, env.admin_op)
    assert result["skipped"] == 1
    assert "已存在" in result["errors"][0]["reason"]


def test_import_existing_user_joins_team(patched_env):
    env = patched_env
    # 预置已存在账号(不在团队):get_tenant_accounts 里只有 exist_user
    env.accounts["other"] = SimpleObj(id="id-other", name="other", email="", phone="")
    result = user_import.import_users(
        [row(username="other", password="忽略")], env.tenant, env.admin_op
    )
    assert result["joined"] == 1 and result["created"] == 0


def test_import_existing_in_team_skips(patched_env):
    env = patched_env
    result = user_import.import_users(
        [row(username="exist_user")], env.tenant, env.admin_op
    )
    assert result["skipped"] == 1
    assert "已在团队" in result["errors"][0]["reason"]


def test_import_super_account_rejected(patched_env):
    env = patched_env
    env.accounts["superadmin"] = SimpleObj(id="id-super", name="superadmin", email="", phone="")
    monkey_ids = {"id-super"}
    import parts.workspace.user_import as ui
    orig_get_super_ids = ui.Account.get_super_ids
    ui.Account.get_super_ids = staticmethod(lambda: ["id-super"])
    try:
        result = user_import.import_users([row(username="superadmin")], env.tenant, env.admin_op)
    finally:
        ui.Account.get_super_ids = staticmethod(orig_get_super_ids)
    assert result["skipped"] == 1
    assert "平台管理员" in result["errors"][0]["reason"]


def test_import_weak_password_fails_new_user(patched_env):
    env = patched_env
    result = user_import.import_users(
        [row(username="weak1", password="123456")], env.tenant, env.super_op
    )
    assert result["failed"] == 1
    assert result["errors"][0]["reason"] == PASSWORD_RULE_MESSAGE
    assert "123456" not in str(result)  # 密码零留痕


def test_import_admin_role_requires_super(patched_env):
    env = patched_env
    rows = [row(username="who1", password="Abcdef12!@", role="管理员")]
    result = user_import.import_users(rows, env.tenant, env.admin_op)
    assert result["failed"] == 1 and "无权限设置管理员" in result["errors"][0]["reason"]
    result2 = user_import.import_users(
        [row(username="who2", password="Abcdef12!@", role="管理员")], env.tenant, env.super_op
    )
    assert result2["created"] == 1
    assert env.calls["join"][-1][2] == "admin"


def test_import_invalid_role(patched_env):
    env = patched_env
    result = user_import.import_users(
        [row(username="who3", password="Abcdef12!@", role="owner")], env.tenant, env.super_op
    )
    assert result["failed"] == 1 and "角色非法" in result["errors"][0]["reason"]


def test_import_file_duplicate_and_empty_name(patched_env):
    env = patched_env
    rows = [
        row(row=2, username="dup", password="Abcdef12!@"),
        row(row=3, username="dup", password="Abcdef12!@"),
        row(row=4, username=""),
    ]
    result = user_import.import_users(rows, env.tenant, env.super_op)
    assert result["created"] == 1
    reasons = {e["reason"] for e in result["errors"]}
    assert "文件内用户名重复" in reasons
    assert "用户名为空" in reasons


def test_import_email_taken(patched_env):
    env = patched_env

    class EmailTakenQuery(SimpleQuery):
        def filter(self, *conds):
            return FilterResult([SimpleObj(id="x")])  # 模拟邮箱被占用

    env.accounts["new2"] = None  # 占位
    import parts.workspace.user_import as ui
    monkey = ui.Account
    orig_query = monkey.query
    monkey.query = EmailTakenQuery({})
    try:
        result = user_import.import_users(
            [row(username="new2", password="Abcdef12!@", email="taken@x.com")],
            env.tenant, env.super_op,
        )
    finally:
        monkey.query = orig_query
    assert result["failed"] == 1 and "邮箱已被其他用户使用" in result["errors"][0]["reason"]
