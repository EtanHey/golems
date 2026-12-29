"""Search requests are hook inputs only. No command in this file runs."""
import json

import pytest

from test_sql_search_batch import request


REPORTED = (
    "git grep -n -E 'DROP TABLE IF EXISTS _tmp_vec_backup|INSERT OR IGNORE INTO kg_entity_chunks|sqlite_path.unlink' "
    "4d0c41d14c3a2238fd5a00704deb5f46a0787752 --"
)


def test_revision_before_path_separator(tmp_path):
    proc = request(tmp_path, REPORTED)
    assert proc.returncode == 0 and json.loads(proc.stdout) == {}, proc.stdout + proc.stderr


@pytest.mark.parametrize("command", [
    "git grep -i -e 'drop database' HEAD -- src",
    "git log -S'DROP TABLE sample'",
    'git log -S "TRUNCATE TABLE" HEAD -- src/schema.sql',
    "git log -G 'drop database|truncate table'",
    'git log -G"DROP TABLE" --',
    "git log --grep='drop table'",
    'git log --grep "truncate table" -- docs',
])
def test_git_history_pattern_is_data(tmp_path, command):
    proc = request(tmp_path, command)
    assert proc.returncode == 0 and json.loads(proc.stdout) == {}, proc.stdout + proc.stderr


# Controls. Any program option, output consumer or extra command keeps the scan.
@pytest.mark.parametrize("command", [
    "git grep -O 'drop table' HEAD --",
    "git grep --open-files-in-pager=viewer 'drop table' HEAD --",
    "git -c core.pager=viewer grep 'drop table' HEAD --",
    "git --config-env=core.pager=VIEWER log -S'drop table'",
    "git log --ext-diff -G 'drop table'",
    "git log --grep='drop table' --output=sql.txt",
    "git log -S'drop table' | sh",
    "git log -G'drop table' | psql",
    REPORTED + " | sqlite3 sample.db",
    REPORTED + " > hits.sql; psql -f hits.sql",
    "git log --grep='drop table' > hits; sh hits",
    "git log -G'words'; sqlite3 sample.db 'drop table sample'",
    "git log -G'drop table'; sqlite3 sample.db 'drop table sample'",
    "git grep 'other' HEAD -- 'drop table'",
    "git log --grep='other' -- 'drop table'",
    'git log -S"drop table $(other)"',
    "git log --grep='truncate table'\nother",
])
def test_git_history_keeps_sql_refusals(tmp_path, command):
    proc = request(tmp_path, command)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    result = json.loads(proc.stdout)
    assert result["decision"] == "block"
    assert "(deleting database data)" in result["reason"], result
