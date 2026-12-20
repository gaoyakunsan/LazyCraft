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
"""团队用户批量导入(Excel 模板)服务端实现。

设计文档: docs/user-import-and-offline-status-design.md 第一部分。
- generate_template(): openpyxl 生成下载模板(含说明与批注);
- parse_import_file(): 内存解析上传的 xlsx(不落盘),按表头列名取数;
- import_users(): 行级校验链 + 行级创建/加入,不整批回滚;
- 密码零留痕: 日志/结果/错误明细一律不含密码。
"""

import io
import logging
import re

from openpyxl import Workbook, load_workbook
from openpyxl.comments import Comment
from openpyxl.styles import Font, PatternFill

from core.account_manager import AccountService, TenantService
from libs.password_policy import PASSWORD_RULE_MESSAGE, validate_password
from models.model_account import Account, RoleTypes

MAX_IMPORT_ROWS = 1000
MAX_FILE_SIZE = 5 * 1024 * 1024

HEADERS = ["用户名", "初始密码", "邮箱", "手机号", "角色"]
HEADERS_NO_ROLE = ["用户名", "初始密码", "邮箱", "手机号"]
REQUIRED_HEADERS = ["用户名", "初始密码"]
# 表头列名 → 内部键(顺序无关,按列名定位)
HEADER_KEY_MAP = {"用户名": "username", "初始密码": "password", "邮箱": "email", "手机号": "phone", "角色": "role"}
REQUIRED_KEYS = ["username", "password"]
ROLE_NORMALIZE = {"普通成员": RoleTypes.NORMAL, "管理员": RoleTypes.ADMIN, "只读": RoleTypes.READONLY}

_EMAIL_RE = re.compile(r"^[\w\.!#$%&'*+\-/=?^_`{|}~]+@([\w-]+\.)+[\w-]{2,}$")


def _cell_str(value):
    """单元格转文本:数值(如被 Excel 转成数字的手机号)还原为整数字符串。"""
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, int):
        return str(value)
    return str(value).strip()


def generate_template(include_role=True) -> bytes:
    """生成导入模板 xlsx(说明区 + 表头批注 + 列宽)。

    include_role=False: 用户管理页(平台批量开通,不绑团队)用 4 列模板,
    不含「角色」列。
    """
    headers = HEADERS if include_role else HEADERS_NO_ROLE
    wb = Workbook()
    ws = wb.active
    ws.title = "用户导入"

    last_col = chr(ord("A") + len(headers) - 1)
    ws.merge_cells(f"A1:{last_col}1")
    if include_role:
        ws["A1"] = "填写说明:带 * 为必填;角色可填 普通成员(默认)/管理员/只读;仅管理员可申请「管理员」角色。"
    else:
        ws["A1"] = "填写说明:带 * 为必填;导入后批量创建平台账号(不加入任何团队)。"
    ws["A1"].font = Font(bold=True)
    ws.merge_cells(f"A2:{last_col}2")
    ws["A2"] = "安全提示:密码为敏感信息,导入完成后请删除本文件;请通过 HTTPS 页面上传。单文件最多 1000 行。"
    ws["A2"].font = Font(color="CC6600")

    ws.append(headers)
    header_fill = PatternFill("solid", fgColor="D9EAD3")
    comments = {
        "用户名": "必填;平台内唯一;重复用户名将被跳过或直接加入团队",
        "初始密码": "必填(新用户);8-30 位,含大小写字母、数字和特殊符号,不含 -;已存在用户忽略此列",
        "邮箱": "选填;需符合邮箱格式且未被其他用户使用",
        "手机号": "选填;未被其他用户使用",
        "角色": "选填;普通成员(默认)/管理员(仅平台超管可设置)/只读",
    }
    for col_idx, header in enumerate(headers, start=1):
        cell = ws.cell(row=3, column=col_idx)
        cell.font = Font(bold=True)
        cell.fill = header_fill
        cell.comment = Comment(comments[header], "LazyCraft")
        ws.column_dimensions[cell.column_letter].width = 24

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def parse_import_file(file_stream):
    """解析上传的 xlsx(内存中,不落盘)。

    Returns:
        list[dict]: 每行 {"row": 行号, "username"/"password"/"email"/"phone"/"role": str}。
    Raises:
        ValueError: 文件级校验失败(缺列/无数据/超上限等)。
    """
    workbook = load_workbook(io.BytesIO(file_stream), read_only=True, data_only=True)
    ws = workbook.active
    rows = list(ws.iter_rows(values_only=True))
    workbook.close()

    header_row_idx, col_map = None, {}
    for idx, row in enumerate(rows[:5]):
        cells = [_cell_str(v) for v in row]
        if "用户名" in cells and "初始密码" in cells:
            header_row_idx = idx
            for col_idx, name in enumerate(cells):
                if name in HEADER_KEY_MAP:
                    col_map[HEADER_KEY_MAP[name]] = col_idx
            break
    if header_row_idx is None or any(k not in col_map for k in REQUIRED_KEYS):
        raise ValueError("表头不合法:必须包含「用户名」和「初始密码」列")

    result = []
    for row_idx, row in enumerate(rows[header_row_idx + 1:], start=header_row_idx + 2):
        values = {key: _cell_str(row[col]) if col < len(row or ()) else "" for key, col in col_map.items()}
        if not any(values.values()):
            continue  # 整行为空,跳过
        result.append({"row": row_idx, **values})
    if not result:
        raise ValueError("无数据行")
    if len(result) > MAX_IMPORT_ROWS:
        raise ValueError("数据行超过 1000 行上限,请拆分文件")
    return result


def _account_in_tenant(tenant_id, account_id, member_ids):
    return account_id in member_ids


def import_users(rows, tenant, operator):
    """逐行校验并导入。返回结果 dict(不含任何密码内容)。

    Args:
        rows (list[dict]): parse_import_file 的输出。
        tenant (Tenant|None): 目标团队;None 表示仅批量创建平台账号(不绑团队,
            角色列忽略)。平台用户管理页与团队页共用本入口。
        operator (Account): 操作者(is_super 决定能否设置管理员)。

    Returns:
        dict: {total, created, joined, skipped, failed, errors: [{row, username, reason}]}。
    """
    member_ids = (
        {str(item["id"]) for item in TenantService.get_tenant_accounts(tenant.id)}
        if tenant is not None
        else set()
    )
    seen_names = set()
    result = {"total": len(rows), "created": 0, "joined": 0, "skipped": 0, "failed": 0, "errors": []}

    def fail(row, username, reason):
        result["failed"] += 1
        result["errors"].append({"row": row, "username": username, "reason": reason})

    for item in rows:
        row = item["row"]
        username = item["username"]
        try:
            if not username:
                fail(row, username, "用户名为空")
                continue
            if len(username) > 255:
                fail(row, username, "用户名过长")
                continue
            if username in seen_names:
                fail(row, username, "文件内用户名重复")
                continue
            seen_names.add(username)

            role = item.get("role") or ""
            if tenant is not None:
                if role:
                    if role in ROLE_NORMALIZE:
                        role = ROLE_NORMALIZE[role]
                    elif role in (RoleTypes.NORMAL, RoleTypes.ADMIN, RoleTypes.READONLY):
                        pass
                    else:
                        fail(row, username, "角色非法(仅支持 普通成员/管理员/只读)")
                        continue
                    if role == RoleTypes.ADMIN and not operator.is_super:
                        fail(row, username, "无权限设置管理员")
                        continue
                else:
                    role = RoleTypes.NORMAL

            account = Account.query.filter_by(name=username).first()
            if account is not None:
                # 已存在:不重建账号。带团队时:已在团队 → 跳过;不在团队 → 直接入团(忽略密码列);
                # 不带团队(平台批量开通)→ 跳过
                if account.id in Account.get_super_ids():
                    result["skipped"] += 1
                    result["errors"].append({
                        "row": row, "username": username,
                        "reason": "平台管理员账号" + ("不可通过导入加入团队" if tenant is not None else ",跳过"),
                    })
                    continue
                if tenant is None:
                    result["skipped"] += 1
                    result["errors"].append({"row": row, "username": username, "reason": "用户已存在,跳过"})
                    continue
                if _account_in_tenant(tenant.id, str(account.id), member_ids):
                    result["skipped"] += 1
                    result["errors"].append({"row": row, "username": username, "reason": "已存在且已在团队中,跳过"})
                else:
                    TenantService.update_tenant_member(tenant.id, account.id, role)
                    result["joined"] += 1
                continue

            password = item.get("password")
            if not validate_password(password):
                fail(row, username, PASSWORD_RULE_MESSAGE)
                continue

            email = item.get("email") or ""
            if email:
                if _EMAIL_RE.match(email) is None:
                    fail(row, username, "邮箱格式错误")
                    continue
                if Account.query.filter(Account.email == email, Account.name != username).first():
                    fail(row, username, "邮箱已被其他用户使用")
                    continue
            phone = item.get("phone") or ""
            if phone and Account.query.filter(Account.phone == phone, Account.name != username).first():
                fail(row, username, "手机号已被其他用户使用")
                continue

            account = AccountService.create_account(username, email, phone, password)
            TenantService.create_private_tenant(account)
            if tenant is not None:
                TenantService.update_tenant_member(tenant.id, account.id, role)
            result["created"] += 1
        except Exception as exc:  # 单行异常不影响其他行
            logging.warning("导入用户第 %s 行失败(%s): %s", row, username, exc)
            fail(row, username, "导入失败:{}".format(exc))

    return result
