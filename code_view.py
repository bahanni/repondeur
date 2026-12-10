"""Affichage des réponses de l'IA image : blocs de code ```lang … ``` avec le thème VS Code Dark+.

format_answer(texte) -> [(morceau, tags)] à insérer dans un tk.Text configuré par configure_tags().
La coloration utilise Pygments, avec les couleurs exactes du thème « Dark+ (default dark) » de VS Code.
"""

from __future__ import annotations

import re
import tkinter as tk

try:
    from pygments.lexers import TextLexer, get_lexer_by_name, guess_lexer
    from pygments.token import Comment, Keyword, Name, Number, Operator, String
    from pygments.util import ClassNotFound
except ImportError:  # sans Pygments : le code reste en police monospace, sans couleurs
    get_lexer_by_name = None

# Couleurs VS Code « Dark+ (default dark) »
VS_BG = "#1e1e1e"
VS_FG = "#d4d4d4"
VS = {
    "kw": "#569cd6",      # def, class, const, True, None…
    "ctrl": "#c586c0",    # if, for, return, import… (mots-clés de contrôle)
    "str": "#ce9178",
    "num": "#b5cea8",
    "com": "#6a9955",
    "func": "#dcdcaa",
    "type": "#4ec9b0",    # classes, types
    "var": "#9cdcfe",     # variables, paramètres, attributs
    "op": "#d4d4d4",
    "tag": "#569cd6",     # balises HTML/XML
    "deco": "#dcdcaa",
}
CONTROL_WORDS = {
    "if", "else", "elif", "for", "while", "do", "return", "try", "except", "finally", "catch", "throw",
    "raise", "with", "break", "continue", "import", "from", "as", "yield", "await", "switch", "case",
    "default", "goto", "pass", "in", "export", "using", "include", "package", "require",
}
BUILTIN_TYPES = {  # en turquoise comme dans VS Code (str, int… sont des classes)
    "str", "int", "float", "bool", "list", "dict", "set", "tuple", "bytes", "object", "type",
    "frozenset", "complex", "bytearray", "range", "Exception", "ValueError", "TypeError", "KeyError",
    "IndexError", "RuntimeError", "String", "Integer", "Object", "List", "Map", "HashMap", "ArrayList",
}
CODE_FONT = ("Consolas", 10)
FENCE_RE = re.compile(r"```[ \t]*([\w+#.\-]*)[^\n]*\n(.*?)(?:```|\Z)", re.S)
HEADER_RE = re.compile(r"^(TITLE|SCREEN|ANSWER):", re.M)
LANG_ALIASES = {"c++": "cpp", "c#": "csharp", "sh": "bash", "shell": "bash", "ps": "powershell",
                "ps1": "powershell", "js": "javascript", "ts": "typescript", "py": "python"}


def configure_tags(w: tk.Text):
    """Styles des blocs de code (à appeler une fois par zone de réponses)."""
    opts = dict(font=CODE_FONT, background=VS_BG, foreground=VS_FG, lmargin1=10, lmargin2=10,
                rmargin=6, spacing1=0, spacing3=0)
    try:
        w.tag_configure("code", lmargincolor=VS_BG, **opts)  # marge gauche sombre (Tk ≥ 8.6.6)
    except tk.TclError:
        w.tag_configure("code", **opts)
    w.tag_configure("code_lang", font=("Segoe UI", 8), foreground="#858585", background="#252526",
                    lmargin1=10, spacing1=4, spacing3=0)
    w.tag_configure("hdr", foreground="#8ab4f8", font=("Segoe UI", 9, "bold"), spacing1=4)
    for name, color in VS.items():
        w.tag_configure(f"vs_{name}", foreground=color)
    w.tag_configure("vs_com", foreground=VS["com"], font=(CODE_FONT[0], CODE_FONT[1], "italic"))
    for name in ["code", "code_lang", *(f"vs_{n}" for n in VS)]:
        w.tag_raise(name)  # passe devant le style « a » du texte normal


def _token_tag(ttype, value: str) -> str | None:
    if get_lexer_by_name is None:
        return None
    if ttype in Comment:
        return "vs_com"
    if ttype in String:
        return "vs_str"
    if ttype in Number:
        return "vs_num"
    if ttype in Keyword.Type:
        return "vs_type"
    if ttype in Keyword.Namespace:
        return "vs_ctrl"
    if ttype in Keyword:
        return "vs_ctrl" if value.strip() in CONTROL_WORDS else "vs_kw"
    if ttype in Name.Function or ttype in Name.Function.Magic:
        return "vs_func"
    if ttype in Name.Class or ttype in Name.Namespace:
        return "vs_type"
    if ttype in Name.Decorator:
        return "vs_deco"
    if ttype in Name.Builtin.Pseudo:
        return "vs_kw"   # self, this
    if ttype in Name.Builtin:
        return "vs_type" if value in BUILTIN_TYPES else "vs_func"  # str, int… / print, len…
    if ttype in Name and value in BUILTIN_TYPES:
        return "vs_type"  # String, List… (Java, C#…)
    if ttype in Operator.Word:
        return "vs_ctrl" if value == "in" else "vs_kw"  # for x in … / and, or, not, is
    if ttype in Name.Tag:
        return "vs_tag"
    if ttype in Name.Attribute or ttype in Name.Variable or ttype in Name.Other or ttype is Name:
        return "vs_var"
    if ttype in Operator:
        return "vs_op"
    return None


def _lexer(lang: str, code: str):
    lang = LANG_ALIASES.get(lang.lower(), lang.lower())
    try:
        return get_lexer_by_name(lang) if lang else guess_lexer(code)
    except ClassNotFound:
        try:
            return guess_lexer(code)
        except ClassNotFound:
            return TextLexer()


def code_segments(code: str, lang: str = "") -> list[tuple[str, tuple]]:
    code = code.rstrip("\n") + "\n"  # le fond sombre s'étend jusqu'au bout de chaque ligne
    segs = [(f" {lang or 'code'}\n", ("code_lang",))]
    if get_lexer_by_name is None:
        return segs + [(code, ("code",))]
    for ttype, value in _lexer(lang, code).get_tokens(code):
        if not value:
            continue
        tag = _token_tag(ttype, value)
        segs.append((value, ("code", tag) if tag else ("code",)))
    return segs


def _text_segments(text: str) -> list[tuple[str, tuple]]:
    """Texte normal : les titres TITLE / SCREEN / ANSWER ressortent."""
    segs, pos = [], 0
    for m in HEADER_RE.finditer(text):
        if m.start() > pos:
            segs.append((text[pos:m.start()], ("a",)))
        segs.append((m.group(0), ("hdr",)))
        pos = m.end()
    if pos < len(text):
        segs.append((text[pos:], ("a",)))
    return segs


def format_answer(text: str) -> list[tuple[str, tuple]]:
    segs, pos = [], 0
    for m in FENCE_RE.finditer(text):
        before = text[pos:m.start()]
        if before:
            segs += _text_segments(before if before.endswith("\n") else before + "\n")
        segs += code_segments(m.group(2), m.group(1))
        pos = m.end()
        if text[pos:pos + 1] == "\n":
            pos += 1  # le saut de ligne après ``` est déjà dans le bloc
    if pos < len(text):
        segs += _text_segments(text[pos:])
    return segs


def extract_code(text: str) -> str:
    """Le code de la partie ANSWER (sinon de tout le texte), blocs séparés par une ligne vide."""
    answer = text.split("ANSWER:", 1)[1] if "ANSWER:" in text else text
    blocks = [m.group(2).rstrip("\n") for m in FENCE_RE.finditer(answer)]
    if not blocks:
        blocks = [m.group(2).rstrip("\n") for m in FENCE_RE.finditer(text)]
    return "\n\n".join(blocks)
