"""Run with `python3 -m translate.move.test_auto` from the repo root."""
from translate.move.auto import _replace_code_references

kotlin = """package com.infomaniak.mail

import com.infomaniak.core.legacy.R as RCore
import com.infomaniak.mail.R

val a = RCore.string.cancel + R.string.oldKey + R.string.oldKeyLonger
val b = com.infomaniak.mail.R.plurals.oldKey
"""
assert _replace_code_references(kotlin, "oldKey", "newKey", is_java=False) == """package com.infomaniak.mail

import com.infomaniak.core.common.R as RCore
import com.infomaniak.core.legacy.R as RCoreLegacy
import com.infomaniak.mail.R

val a = RCoreLegacy.string.cancel + RCore.string.newKey + R.string.oldKeyLonger
val b = RCore.plurals.newKey
"""

unused_r = "package x\n\nimport com.infomaniak.mail.R\n\nval s = R.string.oldKey\n"
assert _replace_code_references(unused_r, "oldKey", "newKey", is_java=False) == \
       "package x\n\nimport com.infomaniak.core.common.R as RCore\n\nval s = RCore.string.newKey\n"

assert _replace_code_references("int x = R.string.oldKey;", "oldKey", "newKey", is_java=True) == \
       "int x = com.infomaniak.core.common.R.string.newKey;"

print("ok")
