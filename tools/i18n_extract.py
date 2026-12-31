#!/usr/bin/env python3
"""TrailPrint3D Web UI i18n extraction, seeding, and validation tool.

Scans all generator HTML pages, shared JS modules, and server-injected UI
labels to maintain `assets/i18n/en.json` and check/seed locale files such as
`assets/i18n/zh.json`.

Usage:
    python3 tools/i18n_extract.py extract --keep-manual
    python3 tools/i18n_extract.py check --lang zh
    python3 tools/i18n_extract.py seed --lang zh [--write]
"""

from __future__ import annotations

import argparse
import html as html_mod
from html.parser import HTMLParser
import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent / 'TrailPrint3D'
I18N_DIR = ROOT / 'assets' / 'i18n'

HTML_FILES = sorted((ROOT / 'generators').glob('*.html'))

JS_SKIP = {'translate.js', 'text_icons.js'}
JS_FILES = sorted(
    p for p in (ROOT / 'assets').glob('*.js') if p.name not in JS_SKIP
)

INLINE_HTML_TAGS = {
    'b', 'strong', 'em', 'i', 'code', 'kbd', 'br', 'small', 'u', 'span', 'a', 'sub', 'sup', 'ul', 'ol', 'li'
}
SKIP_HTML_TAGS = {'script', 'style', 'svg', 'canvas', 'code', 'pre', 'textarea'}
TRANSLATABLE_ATTRS = {'title', 'placeholder', 'aria-label'}

# Map short web language codes to Blender translation.py locale keys for seeding.
BLENDER_LOCALE_MAP = {
    'zh': 'zh_HANS',
    'de': 'de_DE',
    'es': 'es',
    'fr': 'fr_FR',
    'it': 'it_IT',
    'pt': 'pt_BR',
    'ru': 'ru_RU',
}

HAS_LETTER_RE = re.compile(r'[A-Za-z]')
URL_RE = re.compile(r'^(?:https?://|mailto:|data:|/|#|\./|\.\./)')
HEX_COLOR_RE = re.compile(r'^#[0-9a-fA-F]{3,8}$')
SVG_PATH_RE = re.compile(r'^[Mm]\s*-?[\d.][MmLlHhVvCcSsQqTtAaZz\d\s.,\-]*$')
GLSL_RE = re.compile(r'^(?:uniform|varying|precision|attribute)\s+\w+\s+\w+')
CSS_OR_IDENT_RE = re.compile(r'^[a-z0-9_.:/\-]+$')
CAMEL_IDENT_RE = re.compile(r'^[a-z]+[A-Z][A-Za-z0-9_]*$')
UPPER_CONST_RE = re.compile(r'^[A-Z][A-Z0-9_]{2,}$')
HTML_TAG_RE = re.compile(r'<[a-zA-Z][^>]*>')
TAG_NAME_RE = re.compile(r'</?([a-zA-Z0-9-]+)')
ONLY_UNITS_RE = re.compile(r'^[\d\s.,+\-*/%×x°′″()\[\]:;–—·]+(?:mm|cm|m|km|px|pt|deg|%|s|ms|MB|KB|GB)?$')
PURE_NO_TRANSLATE = {
    'TrailPrint3D', 'trailprint3d.com', 'Blender', 'OpenStreetMap', 'OSM',
    'ESA WorldCover', 'WorldCover', 'ESA', 'Overpass', 'GPX', 'GeoJSON',
    'STL', 'OBJ', '3MF', 'SVG', 'DEM', 'GeoTIFF', 'PNG', 'JPG', 'JSON',
    'Discord', 'Patreon', 'Leaflet', 'SRTM', 'USGS', 'COP30', 'COP90',
    'AW3D30', 'NASADEM', 'ALOS', 'RGB', 'HEX', 'XY', 'XYZ', 'UTF-8',
}
# Known single lowercase/short UI words that look like identifiers but ARE real UI text.
KNOWN_SHORT_UI_WORDS = {
    'mm', 'm', 'km', 'px', 'cm', 'off', 'on', 'ok', 'go', 'or', 'to', 'by', 'in', 'of',
    'auto', 'none', 'all', 'add', 'new', 'set', 'use', 'fit', 'pan', 'top', 'pin', 'row',
    'col', 'lat', 'lon', 'min', 'max', 'gap', 'cut', 'end', 'yes', 'no', 'day', 'edit',
    'open', 'save', 'load', 'copy', 'undo', 'redo', 'next', 'back', 'done', 'skip',
    'hide', 'show', 'lock', 'zoom', 'drag', 'drop', 'flat', 'bold', 'dark', 'soft',
    'warm', 'cool', 'pine', 'snow', 'road', 'path', 'city', 'lake', 'park', 'hill',
    'base', 'size', 'name', 'type', 'mode', 'seed', 'text', 'font', 'icon', 'grid',
    'rows', 'cols', 'left', 'right', 'width', 'depth', 'scale', 'angle', 'color',
    'style', 'reset', 'clear', 'apply', 'close', 'start', 'retry', 'build', 'split',
    'merge', 'paint', 'frame', 'mount', 'holes', 'slots', 'hooks', 'bevel', 'label',
    'title', 'trail', 'water', 'roads', 'trees', 'round', 'mixed', 'solid', 'empty',
    'other', 'layer', 'units', 'piece', 'tiles', 'exact', 'small', 'large', 'thick',
    'normal', 'custom', 'center', 'corner', 'square', 'circle', 'bottom', 'height',
    'radius', 'margin', 'offset', 'border', 'smooth', 'export', 'import', 'rename',
    'delete', 'remove', 'cancel', 'search', 'recent', 'forest', 'glacier', 'scree',
    'extras', 'default', 'preview', 'presets', 'history', 'refresh', 'install',
    'loading', 'pending', 'running', 'enabled', 'disabled', 'hexagon', 'octagon',
    'ellipse', 'outline', 'pattern', 'spacing', 'density', 'opacity', 'meters',
    'degrees', 'percent', 'surface', 'terrain', 'element', 'country', 'polygon',
    'segment', 'version', 'profile', 'printer', 'slicer', 'library', 'shadows',
    'lighting', 'material', 'textures', 'contours', 'settings', 'tutorial',
    'download', 'continue', 'finished', 'complete', 'advanced', 'standard',
    'multiple', 'original', 'selected', 'optional', 'required', 'relative',
    'absolute', 'vertical', 'horizontal', 'symmetry', 'rotation', 'position',
    'strength', 'distance', 'diameter', 'thickness', 'tolerance', 'elevation',
    'amplitude', 'precision', 'threshold', 'rectangle', 'buildings', 'farmland',
    'mountain', 'waterway', 'railways', 'footways', 'highways', 'overpass',
    'tutorials', 'backplate', 'connector', 'dovetails', 'engraving', 'embossing',
    'recessed', 'extruded', 'generate', 'download', 'updating', 'checking',
    'applying', 'building', 'fetching', 'creating', 'scanning', 'matching',
    'filtering', 'cleaning', 'preparing', 'rendering', 'exporting', 'importing',
    'uploading', 'connected', 'available', 'installed', 'automatic', 'landscape',
    'portrait', 'contrast', 'metallic', 'roughness', 'wireframe', 'orthographic',
    'perspective', 'compass', 'north', 'south', 'east', 'west',
}


def normalize_ws(s: str) -> str:
    return re.sub(r'\s+', ' ', s).strip()


def normalize_html_fragment(s: str) -> str:
    s = re.sub(r'<br\s*/?>', '<br>', s, flags=re.IGNORECASE)
    s = re.sub(r'\s+', ' ', s).strip()
    return s


def is_translatable_plain(s: str) -> bool:
    s = normalize_ws(s)
    if not s or len(s) < 2:
        return False
    if not HAS_LETTER_RE.search(s):
        return False
    if s in PURE_NO_TRANSLATE:
        return False
    if URL_RE.match(s) or HEX_COLOR_RE.match(s):
        return False
    if SVG_PATH_RE.match(s) or GLSL_RE.match(s):
        return False
    if ONLY_UNITS_RE.match(s):
        return False
    if s.startswith('__') and s.endswith('__'):
        return False
    if s.startswith('var ') or s.startswith('function '):
        return False
    # Filter obvious code / CSS / DOM identifiers when there is no space.
    if ' ' not in s:
        if s.lower() in KNOWN_SHORT_UI_WORDS:
            return True
        if s.startswith('.') or s.startswith('#') or s.startswith('--'):
            return False
        if '/' in s or '\\' in s or '=' in s or '{' in s or '}' in s:
            return False
        if '_' in s and s == s.lower():
            return False
        if CAMEL_IDENT_RE.match(s):
            return False
        if UPPER_CONST_RE.match(s) and s not in {'OSM', 'GPX', 'DEM', 'STL', 'OBJ', '3MF', 'SVG', 'API', 'NEW', 'PRO', 'MAX', 'MIN', 'TOP', 'OFF', 'ON', 'YES', 'NO', 'ALL', 'OK', 'PDF'}:
            return False
        if CSS_OR_IDENT_RE.match(s):
            # Single lowercase token with dots/hyphens like 'btn-send' or 'map.png'
            if '.' in s or '-' in s or ':' in s or '_' in s:
                return False
            # Plain single lowercase word not in known UI words: keep only if >= 4 alpha chars
            if not s.isalpha() or len(s) < 4:
                return False
    # Filter CSS selector-like strings or inline style strings
    if re.match(r'^[.#\[][A-Za-z0-9_\-\[\]="\' >+~,:()]+$', s):
        return False
    if re.search(r';\s*(?:display|position|color|background|margin|padding|width|height|flex|grid|font|border|transform|opacity|z-index)\s*:', s):
        return False
    # Filter CSS media queries, sample filenames, and OSM tag rule syntax examples
    if re.match(r'^\((?:hover|pointer|min-width|max-width|prefers-)[^)]*\)', s):
        return False
    if re.match(r'^[A-Za-z0-9_\-]+\.(?:tif|tiff|gpx|geojson|json|svg|blend|3mf|stl|obj|png|webp)$', s, re.IGNORECASE):
        return False
    if re.match(r'^[a-z_]+=[a-z0-9_|]+(?:\s*,?\s*[a-z_]+=[a-z0-9_|]+)+$', s):
        return False
    # Filter code/GLSL assignment statements ending with ';'
    if s.endswith(';') and '=' in s:
        return False
    return True


def is_translatable_html(s: str) -> bool:
    s = normalize_html_fragment(s)
    if not HTML_TAG_RE.search(s):
        return False
    # Only accept fragments that contain ONLY safe inline formatting tags.
    tags = {m.lower() for m in TAG_NAME_RE.findall(s)}
    if not tags or not tags.issubset(INLINE_HTML_TAGS):
        return False
    # Strip tags and ensure meaningful text remains.
    stripped = normalize_ws(re.sub(r'<[^>]+>', ' ', s))
    return is_translatable_plain(stripped)


# ── HTML Extractor ───────────────────────────────────────────────────────────

class _Node:
    def __init__(self, tag: str, attrs: dict[str, str], skip: bool):
        self.tag = tag
        self.attrs = attrs
        self.skip = skip
        self.children: list[_Node | str] = []

    def has_only_inline_children(self) -> bool:
        has_inline_tag = False
        for c in self.children:
            if isinstance(c, str):
                continue
            if c.tag not in INLINE_HTML_TAGS:
                return False
            has_inline_tag = True
            if not c.has_only_inline_children_recursive():
                return False
        return has_inline_tag

    def has_only_inline_children_recursive(self) -> bool:
        for c in self.children:
            if isinstance(c, str):
                continue
            if c.tag not in INLINE_HTML_TAGS:
                return False
            if not c.has_only_inline_children_recursive():
                return False
        return True

    def render_inner_html(self) -> str:
        parts: list[str] = []
        for c in self.children:
            if isinstance(c, str):
                parts.append(html_mod.escape(c, quote=False))
            else:
                if c.tag == 'br':
                    parts.append('<br>')
                else:
                    attr_str = ''
                    for k, v in c.attrs.items():
                        attr_str += f' {k}="{html_mod.escape(v, quote=True)}"'
                    parts.append(f'<{c.tag}{attr_str}>{c.render_inner_html()}</{c.tag}>')
        return ''.join(parts)


VOID_TAGS = {'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'param', 'source', 'track', 'wbr'}


class _HTMLTextExtractor(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = _Node('root', {}, False)
        self.stack: list[_Node] = [self.root]
        self.scripts: list[str] = []
        self._in_script = False
        self._script_buf: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]):
        t = tag.lower()
        attr_dict = {k.lower(): (v if v is not None else '') for k, v in attrs}
        if t == 'script':
            self._in_script = True
            self._script_buf = []
        parent = self.stack[-1]
        skip = (
            parent.skip
            or t in SKIP_HTML_TAGS
            or attr_dict.get('translate') == 'no'
            or 'tp3d-translate' in attr_dict.get('class', '').split()
        )
        node = _Node(t, attr_dict, skip)
        parent.children.append(node)
        if t not in VOID_TAGS:
            self.stack.append(node)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]):
        t = tag.lower()
        attr_dict = {k.lower(): (v if v is not None else '') for k, v in attrs}
        parent = self.stack[-1]
        skip = parent.skip or t in SKIP_HTML_TAGS or attr_dict.get('translate') == 'no'
        node = _Node(t, attr_dict, skip)
        parent.children.append(node)

    def handle_endtag(self, tag: str):
        t = tag.lower()
        if t == 'script' and self._in_script:
            self._in_script = False
            self.scripts.append(''.join(self._script_buf))
            self._script_buf = []
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == t:
                del self.stack[i:]
                break

    def handle_data(self, data: str):
        if self._in_script:
            self._script_buf.append(data)
            return
        self.stack[-1].children.append(data)


def extract_from_html(path: pathlib.Path, strings: set[str], html_strings: set[str]) -> list[str]:
    text = path.read_text(encoding='utf-8')
    parser = _HTMLTextExtractor()
    parser.feed(text)

    def walk(node: _Node):
        if node.skip and node.tag != 'title':
            return
        for attr in TRANSLATABLE_ATTRS:
            val = node.attrs.get(attr)
            if val:
                norm = normalize_ws(val)
                if is_translatable_plain(norm):
                    strings.add(norm)
        # Check if this element is an inline-HTML container (has both text and inline tags)
        if node.tag not in ('root', 'html', 'head', 'body', 'select', 'optgroup') and node.has_only_inline_children():
            has_direct_text = any(isinstance(c, str) and HAS_LETTER_RE.search(c) for c in node.children)
            if has_direct_text:
                frag = normalize_html_fragment(node.render_inner_html())
                if is_translatable_html(frag):
                    html_strings.add(frag)
                    # Also collect attributes on inline children (e.g., <span title="...">)
                    for c in node.children:
                        if isinstance(c, _Node):
                            for attr in TRANSLATABLE_ATTRS:
                                val = c.attrs.get(attr)
                                if val and is_translatable_plain(normalize_ws(val)):
                                    strings.add(normalize_ws(val))
                    return
        for c in node.children:
            if isinstance(c, str):
                norm = normalize_ws(c)
                if is_translatable_plain(norm):
                    strings.add(norm)
            else:
                walk(c)

    walk(parser.root)
    return parser.scripts


# ── JavaScript Lexer & UI String Extractor ───────────────────────────────────

UI_PROP_KEYS = {
    'title', 'text', 'label', 'waitText', 'placeholder', 'previewCaption',
    'description', 'tooltip', 'hint', 'heading', 'message', 'summary',
    'okLabel', 'cancelLabel', 'confirmLabel', 'emptyText', 'subtitle',
    'badge', 'caption', 'note', 'warning', 'error', 'ariaLabel', 'alt',
    'empty', 'doneText', 'actionLabel', 'buttonLabel', 'confirmText',
    'cancelText', 'shortLabel', 'group', 'category', 'name',
}

UI_ASSIGN_PROPS = {'textContent', 'innerText', 'innerHTML', 'title', 'placeholder', 'alt', 'label'}

UI_CALL_NAMES = {
    'tp3dAlert', 'tp3dConfirm', 'alert', 'confirm', 'tp3dT', 'showToast', 'tp3dToast',
    'setStatus', 'tp3dSetSendState', 'tp3dPpIntroStep', 'tp3dPpOpenStep',
    'tp3dPpApplyStep', 'tp3dPpSettingsStep', 'tp3dPpResultStep', 'segment', 'col',
}


def _decode_js_string(raw: str) -> str:
    """Decode JS string escape sequences (single or double quoted inner body)."""
    out: list[str] = []
    i = 0
    n = len(raw)
    escapes = {'n': '\n', 'r': '\r', 't': '\t', '\\': '\\', "'": "'", '"': '"', '`': '`', '0': '\0'}
    while i < n:
        ch = raw[i]
        if ch == '\\' and i + 1 < n:
            nxt = raw[i + 1]
            if nxt in escapes:
                out.append(escapes[nxt])
                i += 2
            elif nxt == 'u' and i + 5 < n and raw[i + 2] != '{':
                hexpart = raw[i + 2:i + 6]
                try:
                    out.append(chr(int(hexpart, 16)))
                    i += 6
                except ValueError:
                    out.append(ch)
                    i += 1
            elif nxt == 'u' and i + 3 < n and raw[i + 2] == '{':
                end = raw.find('}', i + 3)
                if end != -1:
                    try:
                        out.append(chr(int(raw[i + 3:end], 16)))
                        i = end + 1
                        continue
                    except ValueError:
                        pass
                out.append(ch)
                i += 1
            elif nxt == 'x' and i + 3 < n:
                try:
                    out.append(chr(int(raw[i + 2:i + 4], 16)))
                    i += 4
                except ValueError:
                    out.append(ch)
                    i += 1
            elif nxt == '\n':
                i += 2
            elif nxt == '\r' and i + 2 < n and raw[i + 2] == '\n':
                i += 3
            else:
                out.append(nxt)
                i += 2
        else:
            out.append(ch)
            i += 1
    return ''.join(out)


def tokenize_js(code: str) -> list[tuple[str, str]]:
    """Lightweight JS tokenizer producing ('STR'|'IDENT'|'PUNCT'|'NUM', value)."""
    tokens: list[tuple[str, str]] = []
    i = 0
    n = len(code)
    prev_type = 'PUNCT'
    prev_val = ''
    regex_prev_punct = {'(', '[', '{', ',', ';', ':', '=', '!', '?', '&', '|', '+', '-', '*', '%', '^', '~', '<', '>', '\n', ''}
    regex_prev_kw = {'return', 'case', 'throw', 'in', 'of', 'typeof', 'void', 'delete', 'new', 'else', 'do'}

    while i < n:
        ch = code[i]
        if ch in ' \t\r\n':
            i += 1
            continue
        # Line comment
        if ch == '/' and i + 1 < n and code[i + 1] == '/':
            end = code.find('\n', i + 2)
            i = n if end == -1 else end + 1
            continue
        # Block comment
        if ch == '/' and i + 1 < n and code[i + 1] == '*':
            end = code.find('*/', i + 2)
            i = n if end == -1 else end + 2
            continue
        # Regex literal heuristic
        if ch == '/' and ((prev_type == 'PUNCT' and prev_val in regex_prev_punct) or (prev_type == 'IDENT' and prev_val in regex_prev_kw)):
            j = i + 1
            in_class = False
            while j < n:
                c = code[j]
                if c == '\\':
                    j += 2
                    continue
                if c == '[':
                    in_class = True
                elif c == ']':
                    in_class = False
                elif c == '/' and not in_class:
                    j += 1
                    while j < n and code[j].isalpha():
                        j += 1
                    break
                elif c == '\n':
                    break
                j += 1
            tokens.append(('REGEX', code[i:j]))
            prev_type, prev_val = 'REGEX', ''
            i = j
            continue
        # Single / double quoted strings
        if ch in ("'", '"'):
            quote = ch
            j = i + 1
            while j < n:
                c = code[j]
                if c == '\\':
                    j += 2
                    continue
                if c == quote:
                    break
                j += 1
            val = _decode_js_string(code[i + 1:j])
            tokens.append(('STR', val))
            prev_type, prev_val = 'STR', val
            i = j + 1
            continue
        # Template literal (only extract static template strings without ${})
        if ch == '`':
            j = i + 1
            has_expr = False
            while j < n:
                c = code[j]
                if c == '\\':
                    j += 2
                    continue
                if c == '$' and j + 1 < n and code[j + 1] == '{':
                    has_expr = True
                if c == '`':
                    break
                j += 1
            if not has_expr:
                val = _decode_js_string(code[i + 1:j])
                tokens.append(('STR', val))
                prev_type, prev_val = 'STR', val
            else:
                tokens.append(('TPL', code[i:j + 1]))
                prev_type, prev_val = 'TPL', ''
            i = j + 1
            continue
        # Identifier
        if ch.isalpha() or ch in ('_', '$'):
            j = i + 1
            while j < n and (code[j].isalnum() or code[j] in ('_', '$')):
                j += 1
            ident = code[i:j]
            tokens.append(('IDENT', ident))
            prev_type, prev_val = 'IDENT', ident
            i = j
            continue
        # Number
        if ch.isdigit():
            j = i + 1
            while j < n and (code[j].isalnum() or code[j] == '.'):
                j += 1
            tokens.append(('NUM', code[i:j]))
            prev_type, prev_val = 'NUM', ''
            i = j
            continue
        # Punctuation
        tokens.append(('PUNCT', ch))
        prev_type, prev_val = 'PUNCT', ch
        i += 1
    return tokens


def _read_concat_string(
    tokens: list[tuple[str, str]],
    idx: int,
    const_map: dict[str, str] | None = None,
) -> tuple[str | None, int]:
    """Read `'a' + 'b' + CONST` starting at idx. Returns (combined_string, next_idx)."""
    if idx >= len(tokens):
        return None, idx
    tt0, tv0 = tokens[idx]
    if tt0 == 'STR':
        first = tv0
    elif tt0 == 'IDENT' and const_map and tv0 in const_map:
        first = const_map[tv0]
    else:
        return None, idx
    # Skip if this token is the right-hand tail of a dynamic concatenation (`expr + '...'`).
    if idx > 0 and tokens[idx - 1] == ('PUNCT', '+'):
        return None, idx
    parts = [first]
    i = idx + 1
    while i + 1 < len(tokens) and tokens[i] == ('PUNCT', '+'):
        nt, nv = tokens[i + 1]
        if nt == 'STR':
            parts.append(nv)
            i += 2
        elif nt == 'IDENT' and const_map and nv in const_map:
            parts.append(const_map[nv])
            i += 2
        else:
            break
    # If followed by `+ <non-string>`, this is a dynamic concatenation; handled by patterns.
    if i < len(tokens) and tokens[i] == ('PUNCT', '+'):
        return None, idx
    return ''.join(parts), i


def _is_likely_ui_prose(s: str) -> bool:
    """True if a standalone JS string literal looks like user-visible English prose."""
    norm = normalize_ws(s)
    if not is_translatable_plain(norm):
        return False
    if ' ' not in norm:
        return False
    # Reject CSS declarations, selectors, SVG path commands, font stacks, GLSL, console tags, MIME/HTTP, event lists
    if norm.startswith(('http://', 'https://', 'SELECT ', 'var ', 'function ', 'return ', 'uniform ', 'varying ', 'float ', 'for (', 'if (')):
        return False
    if norm.startswith(('[TP3D', '1px ', '2px ', '3px ', '0 ', 'calc(', 'rgba(', 'color-mix(', 'linear-gradient(', 'translate(', 'scale(', 'rotate(')):
        return False
    if any(tok in norm for tok in ('viewBox=', 'stroke-width=', 'console.', 'application/', 'Content-Type', 'querySelector', 'classList', 'getElementById', 'noopener', 'noreferrer', 'sans-serif', ', serif', 'aria-hidden=')):
        return False
    if re.match(r'^[\d.\-]+\s+[A-Za-z]', norm) and not re.match(r'^\d+\s+(?:mm|m|km|Point|Tile|Piece)', norm):
        return False
    if re.match(r'^[MLHVCSQTAZmlhvcsqtaz]\s*[\-\d.,\s]+$', norm):
        return False
    # Reject space-separated CSS class lists / DOM event lists (all lowercase tokens with hyphens/underscores)
    words = norm.split(' ')
    if all(re.match(r'^[a-z0-9_\-:]+$', w) for w in words):
        return False
    if any(w.startswith(('.', '#', '--', ':scope')) for w in words):
        return False
    # Must start with uppercase letter, digit, or common UI symbol
    if not (norm[0].isupper() or norm[0] in '★🔒ⓘ⚠✔+↩('):
        return False
    return True


def _record_candidate(s: str, strings: set[str], html_strings: set[str], allow_html: bool = True):
    if not s:
        return
    if allow_html and HTML_TAG_RE.search(s):
        frag = normalize_html_fragment(s)
        if is_translatable_html(frag):
            html_strings.add(frag)
            return
        # Extract plain text segments and attributes from larger HTML templates built in JS
        p = _HTMLTextExtractor()
        p.feed(f'<div>{s}</div>')

        def walk(node: _Node):
            if node.skip:
                return
            for attr in TRANSLATABLE_ATTRS:
                val = node.attrs.get(attr)
                if val and is_translatable_plain(normalize_ws(val)):
                    strings.add(normalize_ws(val))
            if node.tag != 'root' and node.has_only_inline_children():
                has_direct_text = any(isinstance(c, str) and HAS_LETTER_RE.search(c) for c in node.children)
                if has_direct_text:
                    sub_frag = normalize_html_fragment(node.render_inner_html())
                    if is_translatable_html(sub_frag):
                        html_strings.add(sub_frag)
                        return
            for c in node.children:
                if isinstance(c, str):
                    norm = normalize_ws(c)
                    if is_translatable_plain(norm):
                        strings.add(norm)
                else:
                    walk(c)

        walk(p.root)
        return

    norm = normalize_ws(s)
    if is_translatable_plain(norm):
        strings.add(norm)


def extract_from_js(code: str, strings: set[str], html_strings: set[str]):
    tokens = tokenize_js(code)
    n = len(tokens)

    # First pass: collect top-level string constants (e.g. var TP3D_PP_TYPE_HELP = '...' + '...')
    const_map: dict[str, str] = {}
    ci = 0
    while ci + 3 < n:
        if tokens[ci] in (('IDENT', 'var'), ('IDENT', 'const'), ('IDENT', 'let')) and tokens[ci + 1][0] == 'IDENT' and tokens[ci + 2] == ('PUNCT', '='):
            cname = tokens[ci + 1][1]
            s_val, nxt = _read_concat_string(tokens, ci + 3, const_map)
            if s_val is not None and (cname.isupper() or cname.startswith('TP3D_')):
                const_map[cname] = s_val
                ci = nxt
                continue
        ci += 1

    i = 0
    while i < n:
        tt, tv = tokens[i]

        # 0. Array of HTML strings joined via `['<h3>...</h3>', ...].join(...)`
        if tokens[i] == ('PUNCT', '['):
            j = i + 1
            arr_parts: list[str] = []
            ok_arr = True
            while j < n and tokens[j] != ('PUNCT', ']'):
                if tokens[j] == ('PUNCT', ','):
                    j += 1
                    continue
                s_elem, nxt_elem = _read_concat_string(tokens, j, const_map)
                if s_elem is not None:
                    arr_parts.append(s_elem)
                    j = nxt_elem
                else:
                    ok_arr = False
                    break
            if ok_arr and arr_parts and j + 3 < n and tokens[j] == ('PUNCT', ']') and tokens[j + 1] == ('PUNCT', '.') and tokens[j + 2] == ('IDENT', 'join'):
                joined = ' '.join(arr_parts)
                if HTML_TAG_RE.search(joined):
                    _record_candidate(joined, strings, html_strings)
                    i = j + 3
                    continue

        # 1. Object property: key: 'str' | ['str1', 'str2']
        if tt in ('IDENT', 'STR') and tv in UI_PROP_KEYS and i + 2 < n and tokens[i + 1] == ('PUNCT', ':'):
            key = tv
            val_i = i + 2
            s, nxt = _read_concat_string(tokens, val_i, const_map)
            if s is not None:
                if key != 'name' or (' ' in s or (s[:1].isupper() and len(s) > 2)):
                    _record_candidate(s, strings, html_strings)
                i = nxt
                continue
            if tokens[val_i] == ('PUNCT', '['):
                j = val_i + 1
                while j < n and tokens[j] != ('PUNCT', ']'):
                    if tokens[j][0] == 'STR':
                        s2, nxt2 = _read_concat_string(tokens, j, const_map)
                        if s2 is not None:
                            _record_candidate(s2, strings, html_strings)
                            j = nxt2
                            continue
                    j += 1
                i = j + 1
                continue

        # 2. Assignment: .textContent = '...', .title = '...', .innerHTML = '...'
        if tt == 'IDENT' and tv in UI_ASSIGN_PROPS and i > 0 and tokens[i - 1] == ('PUNCT', '.') and i + 2 < n and tokens[i + 1] == ('PUNCT', '='):
            s, nxt = _read_concat_string(tokens, i + 2, const_map)
            if s is not None:
                _record_candidate(s, strings, html_strings)
                i = nxt
                continue
            j = i + 2
            depth = 0
            while j < n and j < i + 30:
                if tokens[j] in (('PUNCT', ';'), ('PUNCT', '}')):
                    break
                if tokens[j] == ('PUNCT', '('):
                    depth += 1
                elif tokens[j] == ('PUNCT', ')'):
                    if depth == 0:
                        break
                    depth -= 1
                elif tokens[j] in (('PUNCT', '?'), ('PUNCT', ':')) and j + 1 < n and tokens[j + 1][0] == 'STR':
                    s2, nxt2 = _read_concat_string(tokens, j + 1, const_map)
                    if s2 is not None:
                        _record_candidate(s2, strings, html_strings)
                        j = nxt2
                        continue
                j += 1

        # 3. setAttribute('title'|'placeholder'|'aria-label', '...')
        if tt == 'IDENT' and tv == 'setAttribute' and i + 4 < n and tokens[i + 1] == ('PUNCT', '(') and tokens[i + 2][0] == 'STR' and tokens[i + 2][1] in TRANSLATABLE_ATTRS and tokens[i + 3] == ('PUNCT', ','):
            s, nxt = _read_concat_string(tokens, i + 4, const_map)
            if s is not None:
                _record_candidate(s, strings, html_strings, allow_html=False)
                i = nxt
                continue

        # 4. UI calls: tp3dAlert(...), tp3dSetSendState(...), tp3dPpIntroStep(...), etc.
        if tt == 'IDENT' and tv in UI_CALL_NAMES and i + 2 < n and tokens[i + 1] == ('PUNCT', '('):
            cname = tv
            j = i + 2
            depth = 1
            arg_idx = 0
            while j < n and depth > 0:
                if tokens[j] == ('PUNCT', '('):
                    depth += 1
                elif tokens[j] == ('PUNCT', ')'):
                    depth -= 1
                elif depth == 1 and tokens[j] == ('PUNCT', ','):
                    arg_idx += 1
                elif depth == 1 and (tokens[j][0] == 'STR' or (tokens[j][0] == 'IDENT' and tokens[j][1] in const_map)):
                    s, nxt = _read_concat_string(tokens, j, const_map)
                    if s is not None:
                        # Skip first arg of tp3dPpOpenStep / tp3dPpApplyStep ('tool' id) or setStatus second arg ('warn'/'error')
                        skip_arg = (cname in ('tp3dPpOpenStep', 'tp3dPpApplyStep') and arg_idx == 0) or (cname == 'setStatus' and arg_idx == 1)
                        if not skip_arg:
                            _record_candidate(s, strings, html_strings)
                        j = nxt
                        continue
                j += 1

        # 5. Pair arrays like ['water', 'Water'], ['ROUND', 'Round'], ['opt_id', 'Option Label']
        if tokens[i] == ('PUNCT', '[') and i + 4 < n and tokens[i + 1][0] == 'STR' and tokens[i + 2] == ('PUNCT', ',') and tokens[i + 3][0] == 'STR' and tokens[i + 4] == ('PUNCT', ']'):
            k_str = tokens[i + 1][1]
            v_str = tokens[i + 3][1]
            if re.match(r'^[A-Za-z0-9_\-]+$', k_str) and (v_str[:1].isupper() or ' ' in v_str):
                _record_candidate(v_str, strings, html_strings, allow_html=False)
            i += 5
            continue

        # 5b. *_LABELS = { KEY: 'Human Label', ... } object tables
        if tt == 'IDENT' and tv.endswith('_LABELS') and i + 2 < n and tokens[i + 1] == ('PUNCT', '=') and tokens[i + 2] == ('PUNCT', '{'):
            j = i + 3
            depth = 1
            while j < n and depth > 0:
                if tokens[j] == ('PUNCT', '{'):
                    depth += 1
                elif tokens[j] == ('PUNCT', '}'):
                    depth -= 1
                elif depth == 1 and tokens[j] == ('PUNCT', ':') and j + 1 < n and tokens[j + 1][0] == 'STR':
                    s, nxt = _read_concat_string(tokens, j + 1, const_map)
                    if s is not None:
                        _record_candidate(s, strings, html_strings, allow_html=False)
                        j = nxt
                        continue
                j += 1
            i = j
            continue

        # 6. HTML string literals inside JS (including complete inner elements/titles inside dynamic HTML chunks)
        if tt == 'STR' and ('<' in tv and '>' in tv or 'title="' in tv or 'aria-label="' in tv):
            s, nxt = _read_concat_string(tokens, i, const_map)
            if s is not None and HTML_TAG_RE.search(s):
                _record_candidate(s, strings, html_strings)
                i = nxt
                continue
            # Even in partial HTML concatenation chunks, extract complete `<tag>text</tag>` or `title="..."` / `aria-label="..."`
            for attr_m in re.finditer(r'(?:title|placeholder|aria-label)="([^"<>{]+)"', tv):
                cand = normalize_ws(html_mod.unescape(attr_m.group(1)))
                if is_translatable_plain(cand):
                    strings.add(cand)
            for tag_m in re.finditer(r'<(?:span|div|p|th|td|button|a|h[1-6]|li|summary)\b[^>]*>([^<>]+)</(?:span|div|p|th|td|button|a|h[1-6]|li|summary)>', tv):
                cand = normalize_ws(html_mod.unescape(tag_m.group(1)))
                if is_translatable_plain(cand):
                    strings.add(cand)

        # 7. Standalone UI prose string literals anywhere else in JS (e.g. arrays, helper functions, return values)
        if tt == 'STR':
            s, nxt = _read_concat_string(tokens, i, const_map)
            if s is not None and not HTML_TAG_RE.search(s) and _is_likely_ui_prose(s):
                strings.add(normalize_ws(s))
                i = nxt
                continue

        i += 1


def extract_from_python_sources(strings: set[str]):
    """Extract server-injected labels from picker_server.py and utils/color_styles.py."""
    picker_py = (ROOT / 'picker_server.py').read_text(encoding='utf-8')
    # GENERATOR_MENU = ( ("id", "Label"), ... )
    m = re.search(r'GENERATOR_MENU\s*=\s*\((.*?)\n\)', picker_py, re.S)
    if m:
        for label in re.findall(r'\(\s*["\'][^"\']+["\']\s*,\s*["\']([^"\']+)["\']\s*\)', m.group(1)):
            if is_translatable_plain(label):
                strings.add(normalize_ws(label))
    # User-facing error/status messages returned in JSON responses
    for msg in re.findall(r'["\']message["\']\s*:\s*["\']([^"\']{3,})["\']', picker_py):
        if is_translatable_plain(msg) and '{' not in msg:
            strings.add(normalize_ws(msg))

    color_py = (ROOT / 'utils' / 'color_styles.py').read_text(encoding='utf-8')
    for role_label in re.findall(r'\(\s*"[A-Z0-9]+"\s*,\s*"element_color_[^"]+"\s*,\s*"([^"]+)"\s*\)', color_py):
        if is_translatable_plain(role_label):
            strings.add(normalize_ws(role_label))
    for style_label in re.findall(r'_\(\s*"([^"]+)"\s*\)', color_py):
        if is_translatable_plain(style_label):
            strings.add(normalize_ws(style_label))
    for style_tip in re.findall(r'_tip\(\s*"([^"]+)"\s*\)', color_py):
        if is_translatable_plain(style_tip):
            strings.add(normalize_ws(style_tip))

    # Also extract static user-facing report messages from post_process.py
    # (shown in postProcessGenerator.html even when Blender itself runs in English).
    pp_py = (ROOT / 'post_process.py').read_text(encoding='utf-8')
    for rpt in re.findall(r'_rpt\(\s*"([^"{}]+)"\s*\)', pp_py):
        if is_translatable_plain(rpt):
            strings.add(normalize_ws(rpt))


def collect_all() -> tuple[list[str], list[str]]:
    strings: set[str] = set()
    html_strings: set[str] = set()

    for html_path in HTML_FILES:
        scripts = extract_from_html(html_path, strings, html_strings)
        for sc in scripts:
            extract_from_js(sc, strings, html_strings)

    for js_path in JS_FILES:
        extract_from_js(js_path.read_text(encoding='utf-8'), strings, html_strings)

    extract_from_python_sources(strings)

    return sorted(strings), sorted(html_strings)


def load_blender_translations(lang_code: str) -> dict[str, str]:
    blender_key = BLENDER_LOCALE_MAP.get(lang_code)
    if not blender_key:
        return {}
    sys.path.insert(0, str(ROOT))
    try:
        import translation  # type: ignore
    except ImportError as exc:
        print(f"Could not import Blender translations: {exc}", file=sys.stderr)
        return {}
    raw = translation.translations_dict.get(blender_key, {})
    out: dict[str, str] = {}
    for (_ctx, src), dst in raw.items():
        if src and dst:
            out[normalize_ws(src)] = dst
    return out


def cmd_extract(args):
    strings, html_strings = collect_all()
    I18N_DIR.mkdir(parents=True, exist_ok=True)
    en_path = I18N_DIR / 'en.json'
    existing: dict = {}
    if en_path.is_file():
        existing = json.loads(en_path.read_text(encoding='utf-8'))

    meta = existing.get('_meta') or {
        'code': 'en',
        'label': 'English',
        'short': 'EN',
        'browserTranslationTag': ' (Browser translation)',
        'originalLabel': '↩ English (original)',
        'selectTitle': 'Switch language',
        'selectAriaLabel': 'Switch language',
    }
    patterns = existing.get('patterns', [])

    # Preserve any manually added strings/htmlStrings in en.json too if --keep-manual
    merged_strings = {s: s for s in strings}
    merged_html = {s: s for s in html_strings}
    if args.keep_manual:
        for k, v in existing.get('strings', {}).items():
            merged_strings.setdefault(k, v)
        for k, v in existing.get('htmlStrings', {}).items():
            merged_html.setdefault(k, v)

    payload = {
        '_meta': meta,
        'strings': dict(sorted(merged_strings.items())),
        'htmlStrings': dict(sorted(merged_html.items())),
        'patterns': patterns,
    }
    en_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(f'Wrote {en_path.relative_to(ROOT)}: {len(merged_strings)} strings, {len(merged_html)} htmlStrings, {len(patterns)} patterns')


def cmd_check(args):
    en_path = I18N_DIR / 'en.json'
    if not en_path.is_file():
        print('Missing assets/i18n/en.json. Run `extract` first.', file=sys.stderr)
        sys.exit(1)
    en_data = json.loads(en_path.read_text(encoding='utf-8'))
    lang_path = I18N_DIR / f'{args.lang}.json'
    if not lang_path.is_file():
        print(f'Missing {lang_path.relative_to(ROOT)}', file=sys.stderr)
        sys.exit(1)
    lang_data = json.loads(lang_path.read_text(encoding='utf-8'))

    # Validate regex patterns
    bad_patterns = []
    for idx, pat in enumerate(lang_data.get('patterns', [])):
        try:
            re.compile(pat['match'])
        except (re.error, TypeError, KeyError) as e:
            bad_patterns.append((idx, pat.get('match'), str(e)))

    en_s = set(en_data.get('strings', {}).keys())
    lang_s = lang_data.get('strings', {})
    missing_s = sorted(k for k in en_s if not lang_s.get(k))
    extra_s = sorted(k for k in lang_s if k not in en_s)

    en_h = set(en_data.get('htmlStrings', {}).keys())
    lang_h = lang_data.get('htmlStrings', {})
    missing_h = sorted(k for k in en_h if not lang_h.get(k))
    extra_h = sorted(k for k in lang_h if k not in en_h)

    total = len(en_s) + len(en_h)
    covered = (len(en_s) - len(missing_s)) + (len(en_h) - len(missing_h))
    pct = (covered / total * 100.0) if total else 100.0
    print(f'Locale: {args.lang} ({lang_path.relative_to(ROOT)})')
    print(f'Coverage: {covered}/{total} ({pct:.1f}%) — strings: {len(en_s)-len(missing_s)}/{len(en_s)}, htmlStrings: {len(en_h)-len(missing_h)}/{len(en_h)}, patterns: {len(lang_data.get("patterns", []))}')
    if bad_patterns:
        print(f'Invalid regex patterns ({len(bad_patterns)}):')
        for idx, pat, err in bad_patterns:
            print(f'  [{idx}] {pat}: {err}')
    if args.verbose:
        if missing_s:
            print(f'\nMissing strings ({len(missing_s)}):')
            for k in missing_s:
                print('  ' + repr(k))
        if missing_h:
            print(f'\nMissing htmlStrings ({len(missing_h)}):')
            for k in missing_h:
                print('  ' + repr(k))
        if extra_s or extra_h:
            print(f'\nExtra (manual/dynamic) entries: {len(extra_s)} strings, {len(extra_h)} htmlStrings')
    if bad_patterns or missing_s or missing_h:
        sys.exit(1)


def cmd_seed(args):
    en_path = I18N_DIR / 'en.json'
    if not en_path.is_file():
        print('Missing assets/i18n/en.json. Run `extract` first.', file=sys.stderr)
        sys.exit(1)
    en_data = json.loads(en_path.read_text(encoding='utf-8'))
    lang_path = I18N_DIR / f'{args.lang}.json'
    existing = json.loads(lang_path.read_text(encoding='utf-8')) if lang_path.is_file() else {}
    blender_map = load_blender_translations(args.lang)

    strings_out = dict(existing.get('strings', {}))
    seeded_count = 0
    for k in en_data.get('strings', {}):
        if not strings_out.get(k) and k in blender_map:
            strings_out[k] = blender_map[k]
            seeded_count += 1

    html_out = dict(existing.get('htmlStrings', {}))
    missing_s = [k for k in en_data.get('strings', {}) if not strings_out.get(k)]
    missing_h = [k for k in en_data.get('htmlStrings', {}) if not html_out.get(k)]
    print(f'Seeded {seeded_count} strings from translation.py; remaining untranslated: {len(missing_s)} strings, {len(missing_h)} htmlStrings')

    if args.write:
        meta = existing.get('_meta') or {
            'code': args.lang,
            'label': args.lang,
            'short': args.lang.upper(),
            'browserTranslationTag': ' (Browser translation)',
            'originalLabel': '↩ English (original)',
            'selectTitle': 'Switch language',
            'selectAriaLabel': 'Switch language',
        }
        payload = {
            '_meta': meta,
            'strings': dict(sorted(strings_out.items())),
            'htmlStrings': dict(sorted(html_out.items())),
            'patterns': existing.get('patterns', []),
        }
        lang_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        print(f'Updated {lang_path.relative_to(ROOT)}')


def main():
    ap = argparse.ArgumentParser(description='TrailPrint3D Web UI i18n helper')
    sub = ap.add_subparsers(dest='cmd', required=True)

    p_ext = sub.add_parser('extract', help='Extract English UI strings into assets/i18n/en.json')
    p_ext.add_argument('--keep-manual', action='store_true', default=False)
    p_ext.set_defaults(func=cmd_extract)

    p_chk = sub.add_parser('check', help='Check translation coverage and validate patterns')
    p_chk.add_argument('--lang', required=True)
    p_chk.add_argument('-v', '--verbose', action='store_true')
    p_chk.set_defaults(func=cmd_check)

    p_seed = sub.add_parser('seed', help='Seed locale JSON from translation.py')
    p_seed.add_argument('--lang', required=True)
    p_seed.add_argument('--write', action='store_true')
    p_seed.set_defaults(func=cmd_seed)

    args = ap.parse_args()
    args.func(args)


if __name__ == '__main__':
    main()
