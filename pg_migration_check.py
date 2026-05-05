#!/usr/bin/env python3
"""
pg_migration_check — diff two Postgres schema dumps and flag risky changes.

Compares two SQL files (typically `pg_dump --schema-only` outputs, or
hand-written DDL) and reports the changes that commonly cause production
incidents: dropped columns, NOT NULL added without DEFAULT, type narrowing,
dropped indexes, foreign keys without supporting index.

This is a structural check, not a planner. It cannot tell you whether
your data is compatible with a proposed change — only that the shape of
the change is risky.

Usage:
    python pg_migration_check.py before.sql after.sql
    python pg_migration_check.py before.sql after.sql --format markdown
    python pg_migration_check.py before.sql after.sql --fail-on any
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

# Type families used for "narrowing" detection.
TYPE_FAMILY = {
    "smallint": "int", "integer": "int", "int": "int", "int4": "int",
    "bigint": "int", "int8": "int", "int2": "int",
    "real": "float", "double precision": "float", "float4": "float", "float8": "float",
    "numeric": "numeric", "decimal": "numeric",
    "text": "text", "varchar": "text", "character varying": "text", "char": "text",
    "timestamp": "time", "timestamp without time zone": "time",
    "timestamptz": "time", "timestamp with time zone": "time",
    "date": "date", "time": "time", "interval": "interval",
    "uuid": "uuid", "boolean": "bool", "bool": "bool",
    "json": "json", "jsonb": "json",
    "bytea": "bytea",
}

# Approximate "size order" within an int family. Used for narrowing detection.
INT_SIZE = {"smallint": 2, "int2": 2, "integer": 4, "int": 4, "int4": 4, "bigint": 8, "int8": 8}


@dataclass
class Column:
    name: str
    raw_type: str
    not_null: bool = False
    default: str | None = None
    max_len: int | None = None  # for varchar(N)


@dataclass
class Table:
    name: str
    columns: dict[str, Column] = field(default_factory=dict)
    primary_key: list[str] = field(default_factory=list)
    indexes: dict[str, list[str]] = field(default_factory=dict)  # index name -> columns
    foreign_keys: list[dict] = field(default_factory=list)


@dataclass
class Schema:
    tables: dict[str, Table] = field(default_factory=dict)


SEVERITY_ORDER = {"error": 0, "warning": 1, "info": 2}


# ---------- Parsing ----------

TABLE_RE = re.compile(
    r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?(?:\"?(?:[\w$]+)\"?\.)?\"?(?P<name>[\w$]+)\"?\s*\((?P<body>.*?)\)\s*;",
    re.IGNORECASE | re.DOTALL,
)

COLUMN_LINE_RE = re.compile(
    r"""^\s*"?(?P<name>[\w$]+)"?\s+                       # column name
        (?P<type>
            (?:CHARACTER\s+VARYING|TIMESTAMP\s+WITHOUT\s+TIME\s+ZONE|
               TIMESTAMP\s+WITH\s+TIME\s+ZONE|DOUBLE\s+PRECISION|
               [\w]+)                                      # type name
            (?:\s*\(\s*\d+(?:\s*,\s*\d+)?\s*\))?           # optional (N) or (N,M)
        )
        (?P<rest>.*)$
    """,
    re.IGNORECASE | re.VERBOSE,
)

PK_INLINE_RE = re.compile(r"\bPRIMARY\s+KEY\b", re.IGNORECASE)
PK_BLOCK_RE = re.compile(
    r"PRIMARY\s+KEY\s*\(\s*(?P<cols>[^)]+)\)", re.IGNORECASE
)
INDEX_RE = re.compile(
    r"CREATE\s+(?:UNIQUE\s+)?INDEX\s+(?:IF\s+NOT\s+EXISTS\s+)?\"?(?P<name>[\w$]+)\"?\s+ON\s+(?:\"?\w+\"?\.)?\"?(?P<table>[\w$]+)\"?\s*\((?P<cols>[^)]+)\)\s*;",
    re.IGNORECASE,
)
FK_BLOCK_RE = re.compile(
    r"FOREIGN\s+KEY\s*\(\s*(?P<col>[^)]+)\)\s*REFERENCES\s+\"?(?P<reftable>[\w$]+)\"?\s*\(\s*(?P<refcol>[^)]+)\)",
    re.IGNORECASE,
)


def _strip_comments(sql: str) -> str:
    sql = re.sub(r"--[^\n]*", "", sql)
    sql = re.sub(r"/\*.*?\*/", "", sql, flags=re.DOTALL)
    return sql


def parse_schema(sql: str) -> Schema:
    sql = _strip_comments(sql)
    schema = Schema()

    for m in TABLE_RE.finditer(sql):
        table = Table(name=m.group("name"))
        body = m.group("body")
        # Split on commas at depth 0
        parts: list[str] = []
        depth = 0
        buf: list[str] = []
        for ch in body:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
            if ch == "," and depth == 0:
                parts.append("".join(buf))
                buf = []
            else:
                buf.append(ch)
        if buf:
            parts.append("".join(buf))

        for part in parts:
            part = part.strip()
            if not part:
                continue
            upper = part.upper()
            # Table-level constraints first
            if upper.startswith("PRIMARY KEY"):
                pkm = PK_BLOCK_RE.search(part)
                if pkm:
                    cols = [c.strip().strip('"') for c in pkm.group("cols").split(",")]
                    table.primary_key = cols
                continue
            if upper.startswith("FOREIGN KEY") or upper.startswith("CONSTRAINT"):
                fkm = FK_BLOCK_RE.search(part)
                if fkm:
                    table.foreign_keys.append({
                        "column": fkm.group("col").strip().strip('"'),
                        "ref_table": fkm.group("reftable"),
                        "ref_column": fkm.group("refcol").strip().strip('"'),
                    })
                continue
            if upper.startswith("UNIQUE") or upper.startswith("CHECK"):
                continue

            cm = COLUMN_LINE_RE.match(part)
            if not cm:
                continue
            rest_upper = cm.group("rest").upper()
            type_str = cm.group("type").strip()
            # max length for varchar(N)
            max_len = None
            paren = re.search(r"\(\s*(\d+)\s*\)", type_str)
            if paren and "varying" in type_str.lower() or paren and "varchar" in type_str.lower() or paren and "char" in type_str.lower():
                max_len = int(paren.group(1))
            col = Column(
                name=cm.group("name"),
                raw_type=type_str,
                not_null="NOT NULL" in rest_upper,
                default=_extract_default(cm.group("rest")),
                max_len=max_len,
            )
            table.columns[col.name] = col
            if PK_INLINE_RE.search(cm.group("rest")):
                table.primary_key = [col.name]

        schema.tables[table.name] = table

    for m in INDEX_RE.finditer(sql):
        t = schema.tables.get(m.group("table"))
        if not t:
            continue
        cols = [c.strip().strip('"') for c in m.group("cols").split(",")]
        t.indexes[m.group("name")] = cols

    return schema


def _extract_default(rest: str) -> str | None:
    m = re.search(r"DEFAULT\s+(.+?)(?:\s+NOT\s+NULL|\s*$)", rest, re.IGNORECASE)
    return m.group(1).strip() if m else None


# ---------- Diff rules ----------

def _normalize_type(t: str) -> str:
    return re.sub(r"\s+", " ", t.strip().lower())


def _family(t: str) -> str | None:
    n = _normalize_type(t)
    n = re.sub(r"\s*\(.*\)", "", n)
    return TYPE_FAMILY.get(n)


def diff(before: Schema, after: Schema) -> list[dict]:
    findings: list[dict] = []

    for name, bt in before.tables.items():
        at = after.tables.get(name)
        if at is None:
            findings.append({
                "severity": "error",
                "code": "table-dropped",
                "object": name,
                "message": f"Table '{name}' dropped. Confirm no dependent reads/writes remain in application code.",
            })
            continue

        # Columns
        for cname, bcol in bt.columns.items():
            acol = at.columns.get(cname)
            if acol is None:
                findings.append({
                    "severity": "error",
                    "code": "column-dropped",
                    "object": f"{name}.{cname}",
                    "message": f"Column '{name}.{cname}' dropped. Reads referencing it will error.",
                })
                continue

            if not bcol.not_null and acol.not_null and not acol.default:
                findings.append({
                    "severity": "error",
                    "code": "not-null-without-default",
                    "object": f"{name}.{cname}",
                    "message": f"Column '{name}.{cname}' is now NOT NULL with no DEFAULT. Existing NULL rows will block the migration.",
                })

            bfam, afam = _family(bcol.raw_type), _family(acol.raw_type)
            if bfam and afam and bfam != afam:
                findings.append({
                    "severity": "warning",
                    "code": "column-type-family-change",
                    "object": f"{name}.{cname}",
                    "message": f"Type changed from {bcol.raw_type} to {acol.raw_type} (different family). Verify cast path.",
                })

            # int narrowing
            bnorm = re.sub(r"\s*\(.*\)", "", _normalize_type(bcol.raw_type))
            anorm = re.sub(r"\s*\(.*\)", "", _normalize_type(acol.raw_type))
            if bnorm in INT_SIZE and anorm in INT_SIZE and INT_SIZE[anorm] < INT_SIZE[bnorm]:
                findings.append({
                    "severity": "warning",
                    "code": "int-narrowing",
                    "object": f"{name}.{cname}",
                    "message": f"Integer type narrowed from {bnorm} to {anorm}. Out-of-range values will fail.",
                })

            # varchar shrink
            if bcol.max_len and acol.max_len and acol.max_len < bcol.max_len:
                findings.append({
                    "severity": "warning",
                    "code": "varchar-shrink",
                    "object": f"{name}.{cname}",
                    "message": f"varchar length shrunk from {bcol.max_len} to {acol.max_len}. Existing longer values will fail.",
                })

        # Indexes
        for iname in bt.indexes:
            if iname not in at.indexes:
                findings.append({
                    "severity": "warning",
                    "code": "index-dropped",
                    "object": f"{name}.{iname}",
                    "message": f"Index '{iname}' on '{name}' dropped. Check query plans that may have relied on it.",
                })

        # FKs without supporting index in 'after'
        for fk in at.foreign_keys:
            col = fk["column"]
            has_index = any(col in cols for cols in at.indexes.values())
            if not has_index and col not in at.primary_key:
                findings.append({
                    "severity": "info",
                    "code": "fk-without-index",
                    "object": f"{name}.{col}",
                    "message": f"FK column '{name}.{col}' has no supporting index. Joins and cascading deletes may scan.",
                })

    for name in after.tables:
        if name not in before.tables:
            findings.append({
                "severity": "info",
                "code": "table-added",
                "object": name,
                "message": f"New table '{name}' added.",
            })

    return findings


# ---------- Reporting ----------

def format_text(findings: list[dict]) -> str:
    if not findings:
        return "No findings."
    lines = [f"pg-migration-check — {len(findings)} finding(s):", ""]
    for f in findings:
        lines.append(f"  [{f['severity'].upper():7}] {f['code']:30} {f['object']}")
        lines.append(f"            {f['message']}")
    return "\n".join(lines)


def format_markdown(findings: list[dict]) -> str:
    if not findings:
        return "# pg-migration-check\n\nNo findings.\n"
    out = ["# pg-migration-check report", "", f"Total findings: **{len(findings)}**", ""]
    grouped: dict[str, list[dict]] = {}
    for f in findings:
        grouped.setdefault(f["severity"], []).append(f)
    for sev in ("error", "warning", "info"):
        if sev not in grouped:
            continue
        out.append(f"## {sev.upper()} ({len(grouped[sev])})")
        out.append("")
        for f in grouped[sev]:
            out.append(f"- **{f['code']}** — `{f['object']}`")
            out.append(f"  - {f['message']}")
        out.append("")
    return "\n".join(out)


def format_report(findings: list[dict], fmt: str) -> str:
    findings = sorted(
        findings,
        key=lambda f: (SEVERITY_ORDER.get(f["severity"], 99), f.get("object", "")),
    )
    if fmt == "json":
        return json.dumps({"count": len(findings), "findings": findings}, indent=2)
    if fmt == "markdown":
        return format_markdown(findings)
    return format_text(findings)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Diff two Postgres schema dumps and flag risky changes."
    )
    parser.add_argument("before", help="Path to the older schema SQL file.")
    parser.add_argument("after", help="Path to the newer schema SQL file.")
    parser.add_argument("--format", choices=["text", "json", "markdown"], default="text")
    parser.add_argument("--fail-on", choices=["any", "error", "never"], default="error")
    args = parser.parse_args()

    before_path = Path(args.before)
    after_path = Path(args.after)
    for p in (before_path, after_path):
        if not p.exists():
            print(f"error: file not found: {p}", file=sys.stderr)
            return 2

    before = parse_schema(before_path.read_text())
    after = parse_schema(after_path.read_text())
    findings = diff(before, after)
    print(format_report(findings, args.format))

    if args.fail_on == "any" and findings:
        return 1
    if args.fail_on == "error" and any(f["severity"] == "error" for f in findings):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
