# Streaming SQL lexer and preflight checks for mysqldump restore files
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Iterator

from .errors import SqlScriptError

WORD, IDENT, STRING, OP = "word", "ident", "string", "op"

_FORBIDDEN_TWO = {
    ("CREATE", "DATABASE"): "CREATE DATABASE",
    ("CREATE", "SCHEMA"): "CREATE DATABASE",
    ("DROP", "DATABASE"): "DROP DATABASE",
    ("DROP", "SCHEMA"): "DROP DATABASE",
}

_WORD_RE = re.compile(r"[A-Za-z0-9_$]+")
_SPACE_RE = re.compile(r"[\t\n\x0b\x0c\r ]+")
_DIGITS_RE = re.compile(r"[0-9]*")
_QUOTED_JUMP_RE = {"'": re.compile(r"['\\]"), '"': re.compile(r"[\"\\]"), "`": re.compile(r"`")}

_CODE, _SQUOTE, _DQUOTE, _BACKTICK, _LINE_COMMENT, _BLOCK_COMMENT = range(6)
_QUOTE_STATE = {"'": _SQUOTE, '"': _DQUOTE, "`": _BACKTICK}
_QUOTE_CHAR = {_SQUOTE: "'", _DQUOTE: '"', _BACKTICK: "`"}

_MAX_TOKENS = 6


def _dash_comment_terminator(char: str) -> bool:
    code = ord(char)
    return code <= 0x20 or code == 0x7F


def mysql_version_id(version: str) -> int:
    match = re.match(r"(\d+)\.(\d+)\.(\d+)", version or "")
    if not match:
        raise SqlScriptError(f"khong doc duoc version MySQL tu {version!r}")
    major, minor, patch = (int(part) for part in match.groups())
    return major * 10000 + minor * 100 + patch


@dataclass(frozen=True)
class ScannedStatement:
    offset: int
    tokens: tuple[tuple[str, str | None], ...]
    text: str | None
    truncated: bool


class SqlLexer:

    def __init__(self, *, capture_text: bool, max_capture: int | None = None,
                 server_version: int | None = None) -> None:
        self.capture_text = capture_text
        self.max_capture = max_capture
        self.server_version = server_version
        self._state = _CODE
        self._exec = False
        self._pending_escape = False
        self._offset = 0
        self._saw_delimiter = False
        self._reset_statement()

    def feed_line(self, line: str) -> Iterator[ScannedStatement]:
        index, length = 0, len(line)
        while index < length:
            if self._state == _CODE:
                index, statement = self._step_code(line, index, length)
                if statement is not None:
                    yield statement
            elif self._state in _QUOTE_CHAR:
                index = self._step_quoted(line, index, length)
            elif self._state == _LINE_COMMENT:
                index = self._step_line_comment(line, index)
            else:
                index = self._step_block_comment(line, index)

    def finalize(self) -> Iterator[ScannedStatement]:
        if self._state in _QUOTE_CHAR:
            raise SqlScriptError(f"trich dan {_QUOTE_CHAR[self._state]!r} khong bao gio duoc dong (het file).")
        if self._state == _BLOCK_COMMENT or self._exec:
            raise SqlScriptError("comment /* khong bao gio duoc dong (het file).")
        if self._has_code:
            yield self._emit()

    @property
    def saw_delimiter(self) -> bool:
        return self._saw_delimiter

    def _step_code(self, line: str, index: int, length: int):
        char = line[index]
        pair = line[index:index + 2]

        if self._exec and pair == "*/":
            self._append(pair)
            self._exec = False
            return index + 2, None
        if char in _QUOTE_STATE:
            self._mark_code()
            self._append(char)
            self._state = _QUOTE_STATE[char]
            self._push_token(IDENT if char == "`" else STRING, None)
            return index + 1, None
        if pair == "--" and (index + 2 >= length or _dash_comment_terminator(line[index + 2])):
            self._reject_comment_in_exec("--")
            self._append(pair)
            self._state = _LINE_COMMENT
            return index + 2, None
        if char == "#":
            self._reject_comment_in_exec("#")
            self._append(char)
            self._state = _LINE_COMMENT
            return index + 1, None
        if pair == "/*":
            if line[index + 2:index + 3] == "!":
                return self._open_versioned(line, index), None
            self._reject_comment_in_exec("/*")
            self._append(pair)
            self._state = _BLOCK_COMMENT
            return index + 2, None
        if char == ";" and not self._exec:
            statement = self._emit() if self._has_code else None
            self._append(char)
            self._reset_statement()
            return index + 1, statement
        space = _SPACE_RE.match(line, index)
        if space:
            self._append(space.group())
            return space.end(), None
        self._mark_code()
        word = _WORD_RE.match(line, index)
        if word:
            self._append(word.group())
            self._push_token(WORD, word.group().upper())
            return word.end(), None
        self._append(char)
        self._push_token(OP, char)
        return index + 1, None

    def _open_versioned(self, line: str, index: int) -> int:
        if self._exec:
            raise SqlScriptError(
                f"offset {self._offset}: versioned comment long trong executable comment - hanh vi server "
                f"chua kiem chung, FAIL closed."
            )
        digits = _DIGITS_RE.match(line, index + 3).group()
        end = index + 3 + len(digits)
        if digits and len(digits) != 5:
            raise SqlScriptError(
                f"offset {self._offset}: `/*!` + {len(digits)} chu so - MySQL 8.0.45 chi doc dung 5 chu so "
                f"(do that: 4 va 6 chu so deu ra loi cu phap). mysqldump khong phat dang nay -> FAIL."
            )
        if digits and self.server_version is None:
            raise SqlScriptError(
                f"offset {self._offset}: gap /*!{digits} nhung khong biet version server dich - khong "
                f"quyet dinh duoc noi dung la code hay bi bo qua, FAIL closed."
            )
        if not digits or int(digits) <= self.server_version:
            self._mark_code()
            self._append(line[index:end])
            self._exec = True
        else:
            self._append(line[index:end])
            self._state = _BLOCK_COMMENT
        return end

    def _step_quoted(self, line: str, index: int, length: int) -> int:
        quote = _QUOTE_CHAR[self._state]
        allow_backslash = self._state != _BACKTICK
        if self._pending_escape:
            self._pending_escape = False
            self._append(line[index])
            index += 1
        jump = _QUOTED_JUMP_RE[quote]
        while index < length:
            match = jump.search(line, index)
            if match is None:
                self._append(line[index:])
                return length
            if match.start() > index:
                self._append(line[index:match.start()])
                index = match.start()
            if allow_backslash and line[index] == "\\":
                if index + 1 >= length:
                    self._append("\\")
                    self._pending_escape = True
                    return length
                self._append(line[index:index + 2])
                index += 2
                continue
            if index + 1 < length and line[index + 1] == quote:
                self._append(line[index:index + 2])
                index += 2
                continue
            self._append(quote)
            self._state = _CODE
            return index + 1
        return length

    def _step_line_comment(self, line: str, index: int) -> int:
        newline = line.find("\n", index)
        if newline == -1:
            self._append(line[index:])
            return len(line)
        self._append(line[index:newline + 1])
        self._state = _CODE
        return newline + 1

    def _step_block_comment(self, line: str, index: int) -> int:
        close = line.find("*/", index)
        if close == -1:
            self._append(line[index:])
            return len(line)
        self._append(line[index:close + 2])
        self._state = _CODE
        return close + 2

    def _reject_comment_in_exec(self, opener: str) -> None:
        if self._exec:
            raise SqlScriptError(
                f"offset {self._offset}: comment `{opener}` long trong executable comment - mysqldump khong "
                f"phat dang nay va hanh vi server chua kiem chung, FAIL closed."
            )

    def _mark_code(self) -> None:
        if not self._has_code:
            self._has_code = True
            self._statement_offset = self._offset

    def _append(self, text: str) -> None:
        if self.capture_text and self._has_code:
            if self.max_capture is None:
                self._chunks.append(text)
                self._captured += len(text)
            else:
                room = self.max_capture - self._captured
                if room > 0:
                    self._chunks.append(text[:room])
                    self._captured += min(room, len(text))
                if len(text) > max(room, 0):
                    self._truncated = True
        self._offset += len(text)

    def _push_token(self, kind: str, value: str | None) -> None:
        if len(self._tokens) < _MAX_TOKENS:
            self._tokens.append((kind, value))
            if len(self._tokens) == 1 and (kind, value) == (WORD, "DELIMITER"):
                self._saw_delimiter = True

    def _emit(self) -> ScannedStatement:
        text = "".join(self._chunks).strip() if self.capture_text else None
        return ScannedStatement(self._statement_offset, tuple(self._tokens), text, self._truncated)

    def _reset_statement(self) -> None:
        self._tokens: list[tuple[str, str | None]] = []
        self._chunks: list[str] = []
        self._captured = 0
        self._truncated = False
        self._has_code = False
        self._statement_offset = self._offset if hasattr(self, "_offset") else 0


def _iter_text_lines(text: str) -> Iterator[str]:
    if text.startswith("﻿"):
        text = text[1:]
    start = 0
    while start < len(text):
        newline = text.find("\n", start)
        if newline == -1:
            yield text[start:]
            return
        yield text[start:newline + 1]
        start = newline + 1


def _iter_file_lines(path: str | Path) -> Iterator[str]:
    with open(path, "rb") as handle:
        position = 0
        for number, raw in enumerate(handle):
            try:
                line = raw.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise SqlScriptError(
                    f"{path}: byte khong phai UTF-8 hop le o dong {number + 1} (byte offset "
                    f"{position + exc.start}) - FAIL closed."
                ) from exc
            if number == 0 and line.startswith("﻿"):
                line = line[1:]
            position += len(raw)
            yield line


def _scan(lines: Iterable[str], lexer: SqlLexer) -> Iterator[ScannedStatement]:
    for line in lines:
        yield from lexer.feed_line(line)
    yield from lexer.finalize()
    if lexer.saw_delimiter:
        raise SqlScriptError("gap lenh DELIMITER (lenh cua mysql client) - lexer khong ho tro, FAIL closed.")


def classify_tokens(tokens) -> str | None:
    if not tokens or tokens[0][0] != WORD:
        return None
    if tokens[0][1] == "USE":
        return "USE"
    if len(tokens) >= 2 and tokens[1][0] == WORD:
        return _FORBIDDEN_TWO.get((tokens[0][1], tokens[1][1]))
    return None


MYSQLDUMP_SET_WHITELIST = frozenset({
    "/*!40101 SET @OLD_CHARACTER_SET_CLIENT=@@CHARACTER_SET_CLIENT */",
    "/*!40101 SET @OLD_CHARACTER_SET_RESULTS=@@CHARACTER_SET_RESULTS */",
    "/*!40101 SET @OLD_COLLATION_CONNECTION=@@COLLATION_CONNECTION */",
    "/*!50503 SET NAMES UTF8MB4 */",
    "/*!40103 SET @OLD_TIME_ZONE=@@TIME_ZONE */",
    "/*!40103 SET TIME_ZONE='+00:00' */",
    "/*!40014 SET @OLD_UNIQUE_CHECKS=@@UNIQUE_CHECKS, UNIQUE_CHECKS=0 */",
    "/*!40014 SET @OLD_FOREIGN_KEY_CHECKS=@@FOREIGN_KEY_CHECKS, FOREIGN_KEY_CHECKS=0 */",
    "/*!40101 SET @OLD_SQL_MODE=@@SQL_MODE, SQL_MODE='NO_AUTO_VALUE_ON_ZERO' */",
    "/*!40111 SET @OLD_SQL_NOTES=@@SQL_NOTES, SQL_NOTES=0 */",
    "/*!40101 SET @SAVED_CS_CLIENT = @@CHARACTER_SET_CLIENT */",
    "/*!50503 SET CHARACTER_SET_CLIENT = UTF8MB4 */",
    "/*!40101 SET CHARACTER_SET_CLIENT = @SAVED_CS_CLIENT */",
    "/*!40103 SET TIME_ZONE=@OLD_TIME_ZONE */",
    "/*!40101 SET SQL_MODE=@OLD_SQL_MODE */",
    "/*!40014 SET FOREIGN_KEY_CHECKS=@OLD_FOREIGN_KEY_CHECKS */",
    "/*!40014 SET UNIQUE_CHECKS=@OLD_UNIQUE_CHECKS */",
    "/*!40101 SET CHARACTER_SET_CLIENT=@OLD_CHARACTER_SET_CLIENT */",
    "/*!40101 SET CHARACTER_SET_RESULTS=@OLD_CHARACTER_SET_RESULTS */",
    "/*!40101 SET COLLATION_CONNECTION=@OLD_COLLATION_CONNECTION */",
    "/*!40111 SET SQL_NOTES=@OLD_SQL_NOTES */",
})
_SET_CAPTURE_LIMIT = 512

_TABLE_STATEMENTS = {("INSERT", "INTO"): 2, ("CREATE", "TABLE"): 2, ("ALTER", "TABLE"): 2, ("LOCK", "TABLES"): 2}


def dump_statement_problem(statement: ScannedStatement) -> str | None:
    tokens = statement.tokens
    if not tokens or tokens[0][0] != WORD:
        return "statement khong bat dau bang tu khoa"
    head = tokens[0][1]
    if head == "SET":
        if statement.truncated or not statement.text:
            return "SET dai bat thuong (vuot gioi han capture)"
        normalized = re.sub(r"\s+", " ", statement.text).upper()
        return None if normalized in MYSQLDUMP_SET_WHITELIST else f"SET ngoai whitelist mysqldump: {normalized[:90]}"
    if head == "UNLOCK":
        return None if tokens == ((WORD, "UNLOCK"), (WORD, "TABLES")) else "UNLOCK sai dang"
    if head == "DROP":
        expected = ((WORD, "DROP"), (WORD, "TABLE"), (WORD, "IF"), (WORD, "EXISTS"))
        if tokens[:4] != expected or len(tokens) < 5 or tokens[4][0] != IDENT:
            return "DROP ngoai dang `DROP TABLE IF EXISTS `x``"
        return _qualified_problem(tokens, 5)
    if len(tokens) >= 2 and tokens[1][0] == WORD:
        position = _TABLE_STATEMENTS.get((head, tokens[1][1]))
        if position is not None:
            if len(tokens) <= position or tokens[position][0] != IDENT:
                return f"{head} {tokens[1][1]} khong theo sau boi ten bang `...`"
            return _qualified_problem(tokens, position + 1)
    return f"loai statement ngoai allowlist mysqldump: {head}"


def _qualified_problem(tokens, next_position: int) -> str | None:
    if len(tokens) > next_position and tokens[next_position] == (OP, "."):
        return "ten bang co tien to database (`db`.`bang`) - dump chi duoc tac dong staging cua chinh no"
    return None


def iter_statements(sql_text: str, *, server_version: int | None = None) -> Iterator[ScannedStatement]:
    lexer = SqlLexer(capture_text=True, server_version=server_version)
    yield from _scan(_iter_text_lines(sql_text), lexer)


def classify_forbidden(statement_text: str, *, server_version: int | None = None) -> str | None:
    for statement in iter_statements(statement_text, server_version=server_version):
        label = classify_tokens(statement.tokens)
        if label:
            return label
    return None


def scan_text_for_forbidden(sql_text: str, *, server_version: int | None = None) -> list[tuple[str, int, str]]:
    return [
        (label, statement.offset, (statement.text or "")[:80].replace("\n", " "))
        for statement in iter_statements(sql_text, server_version=server_version)
        if (label := classify_tokens(statement.tokens))
    ]


def scan_file_for_forbidden(path: str | Path, *, server_version: int | None = None) -> list[tuple[str, int, str]]:
    lexer = SqlLexer(capture_text=True, max_capture=_SET_CAPTURE_LIMIT, server_version=server_version)
    return [
        (label, statement.offset, (statement.text or "")[:80].replace("\n", " "))
        for statement in _scan(_iter_file_lines(path), lexer)
        if (label := classify_tokens(statement.tokens))
    ]


_FIRST_IDENT_RE = re.compile(r"`((?:[^`]|``)*)`")


def statement_table(statement: ScannedStatement) -> str | None:
    if not statement.tokens or statement.tokens[0][1] in ("SET", "UNLOCK") or not statement.text:
        return None
    match = _FIRST_IDENT_RE.search(statement.text)
    return match.group(1).replace("``", "`") if match else None


def preflight_dump(path: str | Path, *, server_version: int,
                   expected_tables: Iterable[str] | None = None) -> dict:
    expected = set(expected_tables) if expected_tables is not None else None
    lexer = SqlLexer(capture_text=True, max_capture=_SET_CAPTURE_LIMIT, server_version=server_version)
    findings: list[tuple[str, int, str]] = []
    touched: set[str] = set()
    created: set[str] = set()
    statements = 0
    for statement in _scan(_iter_file_lines(path), lexer):
        statements += 1
        preview = (statement.text or "")[:80].replace("\n", " ")
        label = classify_tokens(statement.tokens)
        if label:
            findings.append((label, statement.offset, preview))
            continue
        problem = dump_statement_problem(statement)
        if problem:
            findings.append((f"NOT_ALLOWLISTED: {problem}", statement.offset, preview))
            continue
        table = statement_table(statement)
        if table is None:
            continue
        touched.add(table)
        if statement.tokens[0][1] == "CREATE":
            created.add(table)
        if expected is not None and table not in expected:
            findings.append((f"UNEXPECTED_TABLE: {table}", statement.offset, preview))
    if expected is not None:
        for table in sorted(expected - created):
            findings.append((f"MISSING_TABLE_DDL: {table}", -1, "dump khong co CREATE TABLE cho bang core nay"))
    return {
        "statements": statements, "findings": findings, "server_version": server_version,
        "tables_touched": sorted(touched), "tables_created": sorted(created),
        "expected_tables": sorted(expected) if expected is not None else None,
    }


def sanitize_setup_sql(sql_text: str, *, server_version: int | None = None) -> list[str]:
    statements: list[str] = []
    for statement in iter_statements(sql_text, server_version=server_version):
        label = classify_tokens(statement.tokens)
        if label == "DROP DATABASE":
            raise SqlScriptError(
                f"setup.sql chua DROP DATABASE tai offset {statement.offset} - tu choi chay."
            )
        if label in ("CREATE DATABASE", "USE"):
            continue
        statements.append(statement.text)
    if not statements:
        raise SqlScriptError("setup.sql khong con statement nao sau khi sanitize - file rong hay sai?")
    return statements
