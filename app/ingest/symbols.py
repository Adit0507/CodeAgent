from __future__ import annotations
import json, logging, os, re, tempfile
from dataclasses import dataclass
from pathlib import Path,PurePosixPath
from typing import Iterable

log = logging.getLogger(__name__)

INDEX_VERSION = 6  
SYMBOLS_NAME = "symbols.json"
EXT_LANG = {
    ".py": "python", ".pyi": "python",
    ".js": "javascript", ".mjs": "javascript", ".cjs": "javascript", ".jsx": "javascript",
    ".ts": "typescript", ".mts": "typescript", ".cts": "typescript", ".tsx": "tsx",
    ".go": "go",
    ".c": "c",
    # .h is ambiguous; the C++ grammar parses nearly all C headers fine, the C grammar
    # chokes on C++ headers.
    ".h": "cpp", ".hpp": "cpp", ".hh": "cpp", ".hxx": "cpp", ".h++": "cpp",
    ".cpp": "cpp", ".cc": "cpp", ".cxx": "cpp", ".c++": "cpp", ".inl": "cpp", ".ipp": "cpp", ".tpp": "cpp",
    ".java": "java",
    ".rs": "rust",
}
LANGUAGES = sorted(set(EXT_LANG.values()))

# Kinds that hold other definitions, for qualified names (Class.method, ns::Type::fn).
_CLASSLIKE = {"class", "struct", "union", "interface", "trait", "enum", "record", "impl"}

@dataclass(frozen=True)
class Symbol:
    name: str  
    qualname: str  
    kind: str       
    path: str
    start: int  
    end: int
    lang: str

    @property
    def is_definition(self) -> bool:
        return self.kind != "declaration"
def language_for(path: str) -> str | None:
    return EXT_LANG.get(PurePosixPath(path.lower()).suffix)

def _text(node) -> str:
    return node.text.decode("utf-8", errors="replace") if node is not None else ""

def _field_text(node, field: str) -> str:
    return _text(node.child_by_field_name(field))

# c++
_C_NAME_TYPES = {
    "identifier", "field_identifier", "qualified_identifier", "destructor_name",
    "operator_name", "template_function", "type_identifier", "operator_cast",
}
_C_WRAPPERS = {
    "pointer_declarator", "reference_declarator", "parenthesized_declarator",
    "function_declarator", "attributed_declarator", "array_declarator",
}
_C_BODY_TYPES = {"compound_statement", "field_initializer_list", "try_statement"}

def _c_unwrap_name(decl) -> str | None:
    """function_declarator -> the name it declares, through pointer/paren wrappers
    (handles `int (*get_fp(void))(int)`)."""
    node = decl.child_by_field_name("declarator")
    for _ in range(16):
        if node is None:
            return None
        if node.type in _C_NAME_TYPES:
            return _text(node)
        if node.type in _C_WRAPPERS:
            nxt = node.child_by_field_name("declarator")
            node = nxt if nxt is not None else (node.named_children[0] if node.named_children else None)
            continue
        return None
    return None

def _c_find_function_declarator(node, skip_bodies: bool = True):
    """BFS for the first function_declarator under a definition, including inside
    ERROR nodes (macro-prefixed functions), but never inside the body."""
    queue = list(node.children)
    while queue:
        n = queue.pop(0)
        if skip_bodies and n.type in _C_BODY_TYPES:
            continue
        if n.type == "function_declarator":
            return n
        if n.type in _C_WRAPPERS or n.type == "ERROR":
            queue.extend(n.children)
    return None

def _c_declared_function(node) -> str | None:
    """For a declaration / field_declaration: the function name if it declares one."""
    d = node.child_by_field_name("declarator")
    while d is not None and d.type in ("pointer_declarator", "reference_declarator", "attributed_declarator"):
        d = d.child_by_field_name("declarator")
    if d is not None and d.type == "function_declarator":
        return _c_unwrap_name(d)
    return None

_CONST_NAME = re.compile(r"^_?[A-Z][A-Z0-9_]*$")
_BLOCK_TYPES = {"compound_statement", "lambda_expression", "for_statement", "for_range_loop", "condition_clause"}


def _inside_block(node) -> bool:
    """True if node sits in a statement block. Locals aren't worth indexing, and this
    also catches bodies of macros like Catch2's `TEST_CASE("x") { ... }`, which parse
    as nameless functions and so don't set in_func."""
    p = node.parent
    while p is not None:
        if p.type in _BLOCK_TYPES:
            return True
        p = p.parent
    return False

def _cpp_short(name: str) -> str:
    depth, start = 0, 0
    for i, ch in enumerate(name):
        if ch == "<":
            depth += 1
        elif ch == ">":
            depth = max(0, depth - 1)
        elif ch == ":" and depth == 0 and name[i : i + 2] == "::":
            start = i + 2
    return name[start:] or name

def _normalize_container(name: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"\s*::\s*", "::", name)).strip()

def _strip_generics(s: str) -> str:
    out, depth = [], 0
    for ch in s:
        if ch == "<":
            depth += 1
        elif ch == ">":
            depth = max(0, depth - 1)
        elif depth == 0:
            out.append(ch)
    return "".join(out).strip()

# walker
class _Walker:
    """One pass over a parse tree, tracking the chain of enclosing containers."""
    def __init__(self,lang: str,path: str):
        self.lang= lang
        self.path= path
        self.sep ="::" if lang in ("c", "cpp", "rust") else "."
        self.out: list[Symbol] = []

    def emit(self, node, name: str, kind: str, containers: list[tuple[str, str]], span_node=None) -> None:
        if self.lang in ("c", "cpp"):
            # `Pool ::on_alloc`, `operator  delete` -> canonical spelling
            name = re.sub(r"\s+", " ", re.sub(r"\s*::\s*", "::", name or "")).strip()
        if not name:
            return
        prefix = self.sep.join(_normalize_container(n) for _, n in containers if n)
        short = _cpp_short(name) if self.lang in ("c", "cpp") else name
        if self.lang in ("c", "cpp") and "::" in name:
            qual = f"{prefix}::{name}" if prefix else name
        else:
            qual = f"{prefix}{self.sep}{short}" if prefix else short
        sn = span_node or node
        start = sn.start_point[0] + 1
        end = sn.end_point[0] + (0 if sn.end_point[1] == 0 and sn.end_point[0] >= start else 1)
        self.out.append(Symbol(short, qual, kind, self.path, start, max(start, end), self.lang))

    def walk(self, root) -> list[Symbol]:
        # iterative DFS
        stack: list[tuple[object, list[tuple[str, str]], bool]] = [(root, [], False)]
        while stack:
            node, containers, in_func = stack.pop()
            pushed = self.visit(node, containers, in_func)
            if pushed is None:
                child_containers, child_in_func = containers, in_func
            else:
                child_containers, child_in_func = pushed
            for child in reversed(node.children):
                if child.is_named:
                    stack.append((child, child_containers, child_in_func))
        self.out.sort(key=lambda s: (s.start, s.end))
        return self.out

    def visit(self, node, containers, in_func):
        """Emit symbols for `node`. Return (containers, in_func) for its children,
        or None to keep the current ones."""
        return getattr(self, f"_v_{self.lang}")(node, containers, in_func)

    @staticmethod
    def _in_class(containers)-> bool:
        return bool(containers) and containers[-1][0] in _CLASSLIKE

    # c++
    def _v_c(self, node, containers, in_func):
        return self._v_cpp(node, containers, in_func)

    def _v_cpp(self, node, containers, in_func):
        t = node.type
        span = node.parent if node.parent is not None and node.parent.type == "template_declaration" else node
        if t == "function_definition":
            ty = node.child_by_field_name("type")
            decl = node.child_by_field_name("declarator")
            if (
                ty is not None
                and ty.type in ("class_specifier", "struct_specifier", "union_specifier")
                and ty.child_by_field_name("body") is None
                and decl is not None
                and decl.type in ("identifier", "type_identifier")
                and node.child_by_field_name("body") is not None
            ):
                kind = {"class_specifier": "class", "struct_specifier": "struct"}.get(ty.type, "union")
                self.emit(node, _text(decl), kind, containers, span)
                return containers + [(kind, _text(decl))], False

            fd = _c_find_function_declarator(node)
            name = _c_unwrap_name(fd) if fd is not None else None
            if not name:
                return None
            kind = "method" if self._in_class(containers) or "::" in name else "function"
            if any(c.type in ("delete_method_clause", "default_method_clause") for c in node.children):
                kind = "declaration"  # `X(const X&) = delete;` has no body to show
            self.emit(node, name, kind, containers, span)
            return containers, True
        if t in ("declaration", "field_declaration") and not in_func:
            name = _c_declared_function(node)
            if name:
                self.emit(node, name, "declaration", containers, span)
            elif t == "declaration" and not self._in_class(containers) and not _inside_block(node):
                quals = {_text(c) for c in node.children if c.type in ("type_qualifier", "storage_class_specifier")}
                if "extern" not in quals:
                    kind = "constant" if quals & {"const", "constexpr", "constinit"} else "variable"
                    for d in node.children_by_field_name("declarator"):
                        target = d.child_by_field_name("declarator") if d.type == "init_declarator" else d
                        while target is not None and target.type in ("pointer_declarator", "reference_declarator"):
                            target = target.child_by_field_name("declarator")
                        if target is not None and target.type == "identifier":
                            self.emit(node, _text(target), kind, containers)
            return None
        if t in ("class_specifier", "struct_specifier", "union_specifier"):
            if node.child_by_field_name("body") is None:
                return None
            name = _strip_generics(_field_text(node, "name"))
            kind = {"class_specifier": "class", "struct_specifier": "struct"}.get(t, "union")
            if name:
                self.emit(node, name, kind, containers, span)
            return containers + [(kind, _cpp_short(name))], in_func
        if t == "enum_specifier" and node.child_by_field_name("body") is not None:
            self.emit(node, _field_text(node, "name"), "enum", containers)
            return None
        if t == "namespace_definition":
            return containers + [("namespace", _field_text(node, "name"))], in_func
        if t == "type_definition":
            d = node.child_by_field_name("declarator")
            if d is not None and d.type == "type_identifier":
                self.emit(node, _text(d), "type", containers)
            return None
        if t == "alias_declaration":
            self.emit(node, _field_text(node, "name"), "type", containers, span)
            return None
        if t == "preproc_function_def":
            self.emit(node, _field_text(node, "name"), "macro", containers)
            return None
        if t == "preproc_def" and node.child_by_field_name("value") is not None:
            self.emit(node, _field_text(node, "name"), "macro", containers)
            return None
        return None

    # python
    def _v_python(self,node, containers,in_func):
        t= node.type
        span= node.parent if node.parent is not None and node.parent.type== "decorated_definition" else node
        if t== "class_definition":
            name = _field_text(node, "name")
            self.emit(node, name, "class", containers, span)
            return containers + [("class", name)], in_func
        if t== "function_definition":
            name= _field_text(node,"name")
            self.emit(node,name, "method" if self._in_class(containers) else "function",containers,span)    
            return containers+ [("function", name)], True
        if t == "assignment" and not in_func:
            left = node.child_by_field_name("left")
            if left is not None and left.type == "identifier" and _CONST_NAME.match(_text(left)):
                target = node.parent if node.parent is not None and node.parent.type == "expression_statement" else node
                self.emit(node, _text(left), "constant", containers, target)
            return None
        return None
        
    # js ts
    def _v_javascript(self, node, containers, in_func):
        t = node.type
        if t in ("function_declaration", "generator_function_declaration"):
            name = _field_text(node, "name")
            self.emit(node, name, "function", containers)
            return containers + [("function", name)], True
        if t in ("class_declaration", "abstract_class_declaration", "class"):
            name = _field_text(node, "name")
            if name:
                self.emit(node, name, "class", containers)
            return containers + [("class", name)], in_func
        if t == "method_definition":
            name = _field_text(node, "name")
            self.emit(node, name, "method", containers)
            return containers + [("function", name)], True
        if t in ("public_field_definition", "field_definition"):
            value = node.child_by_field_name("value")
            if value is not None and value.type in ("arrow_function", "function_expression", "function"):
                self.emit(node, _field_text(node, "name") or _field_text(node, "property"), "method", containers)
            return None
        if t == "variable_declarator":
            value = node.child_by_field_name("value")
            name_node = node.child_by_field_name("name")
            if value is not None and name_node is not None and name_node.type == "identifier":
                if value.type in ("arrow_function", "function_expression", "function", "generator_function"):
                    span = node.parent if node.parent is not None and node.parent.type in (
                        "lexical_declaration", "variable_declaration") else node
                    self.emit(node, _text(name_node), "function", containers, span)
                    return containers + [("function", _text(name_node))], True
                if value.type == "class":
                    self.emit(node, _text(name_node), "class", containers)
                    return None
            decl = node.parent
            if (
                not in_func and name_node is not None and name_node.type == "identifier"
                and decl is not None and decl.type in ("lexical_declaration", "variable_declaration")
                and decl.parent is not None and decl.parent.type in ("program", "export_statement", "statement_block")
                and (decl.parent.type != "statement_block" or (decl.parent.parent is not None
                                                            and decl.parent.parent.type in ("internal_module", "module")))
            ):
                is_const = bool(decl.children) and _text(decl.children[0]) == "const"
                self.emit(node, _text(name_node), "constant" if is_const else "variable", containers, decl)
            return None
        if t == "interface_declaration":
            name = _field_text(node, "name")
            self.emit(node, name, "interface", containers)
            return containers + [("interface", name)], in_func
        if t == "type_alias_declaration":
            self.emit(node, _field_text(node, "name"), "type", containers)
            return None
        if t == "enum_declaration":
            self.emit(node, _field_text(node, "name"), "enum", containers)
            return None
        if t in ("internal_module", "module"):
            return containers + [("namespace", _field_text(node, "name"))], in_func
        return None

    _v_typescript = _v_javascript
    _v_tsx = _v_javascript

    # go
    def _v_go(self, node, containers, in_func):
        t = node.type
        if t == "function_declaration":
            self.emit(node, _field_text(node, "name"), "function", containers)
            return containers, True
        if t == "method_declaration":
            recv = node.child_by_field_name("receiver")
            rtype = ""
            if recv is not None:
                q = list(recv.named_children)
                while q: 
                    n = q.pop(0)
                    if n.type == "type_identifier":
                        rtype = _text(n)
                        break
                    q.extend(n.named_children)
            self.emit(node, _field_text(node, "name"), "method", containers + [("struct", rtype)])
            return containers, True
        if t in ("const_spec", "var_spec") and not in_func:
            for name in node.children_by_field_name("name"):
                if name.type == "identifier":  # the field list also holds the commas
                    self.emit(node, _text(name), "constant" if t == "const_spec" else "variable", containers)
            return None
        if t == "type_spec":
            ty = node.child_by_field_name("type")
            kind = {"struct_type": "struct", "interface_type": "interface"}.get(ty.type if ty else "", "type")
            self.emit(node, _field_text(node, "name"), kind, containers)
            return None
        return None

    # -- java --
    def _v_java(self, node, containers, in_func):
        t = node.type
        kinds = {
            "class_declaration": "class", "interface_declaration": "interface", "enum_declaration": "enum",
            "record_declaration": "record", "annotation_type_declaration": "interface",
        }
        if t in kinds:
            name = _field_text(node, "name")
            self.emit(node, name, kinds[t], containers)
            return containers + [(kinds[t], name)], in_func
        if t in ("method_declaration", "constructor_declaration"):
            self.emit(node, _field_text(node, "name"), "method", containers)
            return containers, True
        if t == "field_declaration":
            mods = next((c for c in node.children if c.type == "modifiers"), None)
            words = set(_text(mods).split()) if mods is not None else set()
            if {"static", "final"} <= words:  # `static final int MAX = 10;`
                for d in node.children_by_field_name("declarator"):
                    if d.type == "variable_declarator":
                        self.emit(node, _field_text(d, "name"), "constant", containers)
            return None
        return None

    # rust
    def _v_rust(self, node, containers, in_func):
        t = node.type
        if t == "function_item":
            kind = "method" if self._in_class(containers) else "function"
            self.emit(node, _field_text(node, "name"), kind, containers)
            return containers, True
        if t == "function_signature_item":
            self.emit(node, _field_text(node, "name"), "declaration", containers)
            return None
        kinds = {"struct_item": "struct", "enum_item": "enum", "union_item": "union", "type_item": "type"}
        if t in kinds:
            self.emit(node, _field_text(node, "name"), kinds[t], containers)
            return None
        if t == "trait_item":
            name = _field_text(node, "name")
            self.emit(node, name, "trait", containers)
            return containers + [("trait", name)], in_func
        if t == "impl_item":
            return containers + [("impl", _strip_generics(_field_text(node, "type")))], in_func
        if t == "mod_item":
            return containers + [("namespace", _field_text(node, "name"))], in_func
        if t == "macro_definition":
            self.emit(node, _field_text(node, "name"), "macro", containers)
            return None
        if t in ("const_item", "static_item") and not in_func:
            self.emit(node, _field_text(node, "name"), "constant", containers)
            return None
        return None

# building andd persistence
@dataclass
class SymbolIndex:
    symbols: list[Symbol]
    files_indexed:int
    files_with_errors:int
    unavailable_languages: list[str]

    def to_json(self)->str:
        return json.dumps({
            "version": INDEX_VERSION,
            "files_indexed": self.files_indexed,
            "files_with_errors": self.files_with_errors,
            "unavailable_languages": self.unavailable_languages,
            "symbols": [[s.name, s.qualname, s.kind, s.path, s.start, s.end, s.lang] for s in self.symbols],
        })

    @classmethod
    def from_json(cls, text:str)-> SymbolIndex |None:
        data= json.loads(text)
        if data.get("version")!= INDEX_VERSION:
            return None
        return cls(
            symbols=[Symbol(*row) for row in data["symbols"]],
            files_indexed=data["files_indexed"],
            files_with_errors=data["files_with_errors"],
            unavailable_languages=data["unavailable_languages"],
        )

_EXPORT_MACRO_RE = re.compile(rb"\b(?:class|struct|union)\s+([A-Z_][A-Z0-9_]*)(?=\s+[A-Za-z_]\w*\s*(?:final\s*)?[:{])")
_BARE_MACRO_LINE_RE = re.compile(rb"(?m)^[ \t]*([A-Z_][A-Z0-9_]{2,})[ \t]*(?://[^\n]*)?\r?$")

def _blank_group(m: re.Match) -> bytes:
    return m.group(0)[: m.start(1) - m.start(0)] + b" " * len(m.group(1)) + m.group(0)[m.end(1) - m.start(0) :]


def _mask_export_macros(src: bytes) -> bytes:
    src = _BARE_MACRO_LINE_RE.sub(_blank_group, src)
    if b"class" in src or b"struct" in src or b"union" in src:
        src = _EXPORT_MACRO_RE.sub(_blank_group, src)
    return src

def _load_parsers(langs:Iterable[str])-> tuple[dict,list[str]]:
    from tree_sitter_language_pack import get_parser

    parsers, missing={},[]
    for lang in sorted(set(langs)):
        try:
            parsers[lang] = get_parser(lang)  
        except Exception as e:  
            log.warning("tree-sitter grammar for %s unavailable: %s", lang, e)
            missing.append(lang)
    return parsers, missing

def build_symbol_index(root: Path, paths: Iterable[str])-> SymbolIndex:
    """ parse every supported file under root """
    by_lang: dict[str, list[str]]= {}
    for p in paths:
        lang =language_for(p)
        if lang:
            by_lang.setdefault(lang, []).append(p)
    parsers,missing =_load_parsers(by_lang)
    symbols: list[Symbol] = []
    indexed = errors = 0
    for lang, files in by_lang.items():
        parser = parsers.get(lang)
        if parser is None:
            continue
        for p in files:
            src = (root / p).read_bytes()
            if lang in ("c", "cpp"):
                src = _mask_export_macros(src)
            tree = parser.parse(src)
            indexed += 1
            errors += tree.root_node.has_error
            symbols.extend(_Walker(lang, p).walk(tree.root_node))
    symbols.sort(key=lambda s: (s.path, s.start))
    return SymbolIndex(symbols, indexed, errors, missing)

def save_symbol_index(index: SymbolIndex, snapshot_dir: Path) -> None:
    fd, tmp = tempfile.mkstemp(dir=snapshot_dir, prefix=".symbols-", suffix=".json")
    with os.fdopen(fd, "w") as f:
        f.write(index.to_json())
    os.replace(tmp, snapshot_dir / SYMBOLS_NAME)


def load_or_build_symbol_index(snapshot_dir: Path, root: Path, paths: Iterable[str]) -> SymbolIndex:
    """ snapshotsfrom before index existed are indexed on first use """
    f = snapshot_dir / SYMBOLS_NAME
    if f.is_file():
        idx = SymbolIndex.from_json(f.read_text())
        if idx is not None:
            return idx
    idx = build_symbol_index(root, paths)
    save_symbol_index(idx, snapshot_dir)
    return idx

    
