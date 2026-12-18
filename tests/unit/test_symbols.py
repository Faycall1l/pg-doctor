from pathlib import Path

from pgdoctor.core.provenance import Provenance
from pgdoctor.sources.guc import GUC_C_PATHS, Alternative, Expr, GucParameter, GucType, parse_guc
from pgdoctor.sources.symbols import SymbolTable, enum_options, parse_symbols, resolve_default

FIXTURES = Path(__file__).parents[1] / "fixtures" / "postgres"

# Excerpts in the shape of the 18.7 headers.
BUFMGR_H = """\
#ifndef BUFMGR_H
#define BUFMGR_H

#define DEFAULT_EFFECTIVE_IO_CONCURRENCY 16	/* comment */
#define DEFAULT_IO_COMBINE_LIMIT Min(MAX_IO_COMBINE_LIMIT, (128 * 1024) / BLCKSZ)
#define BufferIsValid(b) ((b) != 0)

#endif							/* BUFMGR_H */
"""

CONFIG_MANUAL_H = """\
#ifdef HAVE_SYNC_FILE_RANGE
#define DEFAULT_CHECKPOINT_FLUSH_AFTER 32
#else
#define DEFAULT_CHECKPOINT_FLUSH_AFTER 0
#endif
#define DEFAULT_XLOG_SEG_SIZE	(16*1024*1024)
#define DEFAULT_PGSOCKET_DIR  "/tmp"
"""

DSM_H = """\
#define DSM_IMPL_POSIX 1
#define DSM_IMPL_SYSV 2
#define DEFAULT_DYNAMIC_SHARED_MEMORY_TYPE DSM_IMPL_POSIX
"""

DSM_C = """\
const struct config_enum_entry dynamic_shared_memory_options[] = {
	{"posix", DSM_IMPL_POSIX, false},
	{"sysv", DSM_IMPL_SYSV, false},
	{NULL, 0, false}
};
"""

WAL_LEVEL_C = """\
const struct config_enum_entry wal_level_options[] = {
	{"minimal", WAL_LEVEL_MINIMAL, false},
	{"archive", WAL_LEVEL_REPLICA, true},	/* deprecated */
	{"replica", WAL_LEVEL_REPLICA, false},
	{NULL, 0, false}
};
"""


def table(*files: tuple[str, str]) -> SymbolTable:
    t = SymbolTable()
    for path, text in files:
        t.add(*parse_symbols(text, "REL_18_7", path))
    return t


def param(
    name: str, boot: str | Expr, gtype: GucType = GucType.INT, options: str | None = None
) -> GucParameter:
    return GucParameter(
        name=name,
        type=gtype,
        context="PGC_USERSET",
        group="RESOURCES",
        short_desc="",
        long_desc=None,
        flags=frozenset(),
        boot_val=Expr.of(boot) if isinstance(boot, str) else boot,
        min=None,
        max=None,
        enum_options=options,
        build_condition=None,
        provenance=Provenance.lines(GUC_C_PATHS[1], "REL_18_7", 1),
    )


def test_defines_skip_guards_and_function_macros() -> None:
    definitions, options = parse_symbols(BUFMGR_H, "REL_18_7", "src/include/storage/bufmgr.h")
    assert [(d.name, d.condition, d.body) for d in definitions] == [
        ("DEFAULT_EFFECTIVE_IO_CONCURRENCY", None, "16"),
        ("DEFAULT_IO_COMBINE_LIMIT", None, "Min(MAX_IO_COMBINE_LIMIT, (128 * 1024) / BLCKSZ)"),
    ]
    assert definitions[0].provenance.line_start == 4
    assert options == {}


def test_macro_resolves_with_its_definition_as_evidence() -> None:
    t = table(("src/include/storage/bufmgr.h", BUFMGR_H))
    r = resolve_default(param("effective_io_concurrency", "DEFAULT_EFFECTIVE_IO_CONCURRENCY"), t)
    assert r.value == Expr.of("16")
    assert r.evidence is not None
    assert r.evidence.url.endswith("storage/bufmgr.h#L4")
    assert r.unresolved == frozenset()


def test_conditional_macro_gives_alternatives() -> None:
    t = table(("src/include/pg_config_manual.h", CONFIG_MANUAL_H))
    r = resolve_default(param("checkpoint_flush_after", "DEFAULT_CHECKPOINT_FLUSH_AFTER"), t)
    assert r.value.alternatives == (
        Alternative("defined(HAVE_SYNC_FILE_RANGE)", "32"),
        Alternative("!(defined(HAVE_SYNC_FILE_RANGE))", "0"),
    )


def test_compound_bodies_are_parenthesized_and_unknowns_reported() -> None:
    t = table(("src/include/pg_config_manual.h", CONFIG_MANUAL_H))
    r = resolve_default(param("x", "64 * DEFAULT_XLOG_SEG_SIZE / XLOG_BLCKSZ"), t)
    assert r.value == Expr.of("64 * (16*1024*1024) / XLOG_BLCKSZ")
    assert r.unresolved == {"XLOG_BLCKSZ"}


def test_string_macro() -> None:
    t = table(("src/include/pg_config_manual.h", CONFIG_MANUAL_H))
    r = resolve_default(param("unix_socket_directories", "DEFAULT_PGSOCKET_DIR", GucType.STRING), t)
    assert r.value == Expr.of('"/tmp"')


def test_enum_resolves_to_option_label_not_to_the_symbols_number() -> None:
    t = table(
        ("src/include/storage/dsm_impl.h", DSM_H),
        ("src/backend/storage/ipc/dsm_impl.c", DSM_C),
    )
    p = param(
        "dynamic_shared_memory_type",
        "DEFAULT_DYNAMIC_SHARED_MEMORY_TYPE",
        GucType.ENUM,
        "dynamic_shared_memory_options",
    )
    r = resolve_default(p, t)
    assert r.value == Expr.of('"posix"')
    assert r.evidence is not None
    assert r.evidence.url.endswith("dsm_impl.c#L2")


def test_enum_prefers_the_visible_label() -> None:
    t = table(("src/backend/access/rmgrdesc/xlogdesc.c", WAL_LEVEL_C))
    p = param("wal_level", "WAL_LEVEL_REPLICA", GucType.ENUM, "wal_level_options")
    assert resolve_default(p, t).value == Expr.of('"replica"')


def test_literal_defaults_are_unchanged() -> None:
    r = resolve_default(param("max_connections", "100"), SymbolTable())
    assert r.value == Expr.of("100")
    assert r.evidence is None


def test_option_tables_of_a_real_guc_file() -> None:
    path = GUC_C_PATHS[1]
    text = (FIXTURES / "guc_tables.c.REL_18_7").read_text()
    t = table((path, text))
    params = {p.name: p for p in parse_guc(text, "REL_18_7", path)}
    assert resolve_default(params["bytea_output"], t).value == Expr.of('"hex"')
    assert resolve_default(params["client_min_messages"], t).value == Expr.of('"notice"')
    assert resolve_default(params["ssl_min_protocol_version"], t).value == Expr.of('"TLSv1.2"')


def test_macro_defined_only_under_a_condition_keeps_the_outside_value() -> None:
    guc = '#ifndef PG_KRB_SRVTAB\n#define PG_KRB_SRVTAB ""\n#endif\n'
    t = table((GUC_C_PATHS[1], guc))
    r = resolve_default(param("krb_server_keyfile", "PG_KRB_SRVTAB", GucType.STRING), t)
    assert r.value.alternatives == (
        Alternative("!defined(PG_KRB_SRVTAB)", '""'),
        Alternative("!((!defined(PG_KRB_SRVTAB)))", "PG_KRB_SRVTAB"),
    )
    assert r.unresolved == {"PG_KRB_SRVTAB"}


def test_enum_options_include_hidden_entries_and_honour_an_offset() -> None:
    path = GUC_C_PATHS[1]
    text = (FIXTURES / "guc_tables.c.REL_18_7").read_text()
    t = table((path, text))
    params = {p.name: p for p in parse_guc(text, "REL_18_7", path)}
    labels = [e.label for e in enum_options(params["wal_compression"], t)]
    assert "off" in labels
    assert any(e.hidden for e in enum_options(params["wal_compression"], t))
    # ssl_protocol_versions_info + 1: the empty "any" entry is skipped.
    minimum = [e.label for e in enum_options(params["ssl_min_protocol_version"], t)]
    maximum = [e.label for e in enum_options(params["ssl_max_protocol_version"], t)]
    assert maximum[0] == ""
    assert minimum == maximum[1:]
    assert enum_options(params["work_mem"], t) == []
