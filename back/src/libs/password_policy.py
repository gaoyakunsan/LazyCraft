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
"""密码强度策略(服务端单一实现)。

规则与前端添加用户表单(user/list/pageModel.tsx 的 validator)逐字对齐:
8-30 位、必须含小写字母+大写字母+数字+特殊符号、不含 `-`。
此前该规则只在前端,服务端(如 /account/add_user)不校验;
Excel 批量导入绕过前端表单,必须由服务端强制(docs/user-import-and-offline-status-design.md)。
"""

import re

PASSWORD_RULE_MESSAGE = "密码需 8-30 位且包含大小写字母、数字和特殊符号"


def validate_password(password) -> bool:
    """校验密码是否符合平台策略。任意非字符串输入视为不合格。"""
    if not isinstance(password, str):
        return False
    # 长度 8-30 且不含 '-'
    if len(password) < 8 or len(password) > 30 or "-" in password:
        return False
    if not re.search(r"[a-z]", password):
        return False
    if not re.search(r"[A-Z]", password):
        return False
    if not re.search(r"[0-9]", password):
        return False
    # 特殊符号:非字母数字且非空白(与前端 [^A-Za-z0-9\s] 一致)
    if not re.search(r"[^A-Za-z0-9\s]", password):
        return False
    return True
