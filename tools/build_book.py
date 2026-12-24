#!/usr/bin/env python3
"""Rebuild book/ from an ai-security-mastery checkout (book version 2 layout).

Usage: python3 tools/build_book.py /path/to/ai-security-mastery

Writes book/sections/<sid>.html (one file per section, loaded on demand) and
refreshes the table of contents and the section count in book/index.html.

The build stops on any field or block type it does not know, and replaces the
existing pages only after every section has rendered.
"""
import glob, html, json, os, re, shutil, sys, tempfile
import yaml

SITE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'book')
WORDS = {'ai': 'AI', 'ml': 'ML', 'llm': 'LLM', 'llms': 'LLMs', 'owasp': 'OWASP', 'atlas': 'ATLAS', 'nist': 'NIST',
         'gpt': 'GPT', 'rlhf': 'RLHF', 'rag': 'RAG', 'api': 'API', 'nlp': 'NLP', 'id': 'ID'}
# Record keeping that is deliberately not shown on the site.
HIDDEN = {'updated', 'version', 'authors', 'section_info'}


class LayoutError(Exception):
    pass


class Fields:
    """A mapping whose keys must all be used; close() stops on leftovers."""

    def __init__(self, data, where):
        if not isinstance(data, dict):
            raise LayoutError(f'{where}: expected a mapping, found {type(data).__name__}')
        self.data, self.where = dict(data), where

    def __contains__(self, key):
        return key in self.data

    def take(self, key, *default):
        if key in self.data:
            return self.data.pop(key)
        if default:
            return default[0]
        raise LayoutError(f'{self.where}: missing "{key}"')

    def close(self):
        if self.data:
            raise LayoutError(f'{self.where}: unknown field(s) {sorted(self.data)}')


def esc(value):
    return html.escape(str(value).strip('\n'), quote=False)


def label(key):
    words = str(key).replace('_', ' ').split()
    words = [WORDS.get(w.lower(), w) for w in words]
    return ' '.join([words[0][:1].upper() + words[0][1:]] + words[1:]) if words else ''


INLINE = re.compile(r'(?P<url>https?://[^\s<>"\'`]+)|`(?P<code>[^`\n]+)`')


def inline(value):
    """Escaped text with links and `code`; anything else stays as written."""
    if isinstance(value, bool) or isinstance(value, (int, float)):
        return esc(value)
    if not isinstance(value, str):
        raise LayoutError(f'expected text, found {type(value).__name__}: {value!r:.80}')
    text = value.strip('\n')
    if '```' in text:
        return esc(text)
    out, pos = [], 0
    for m in INLINE.finditer(text):
        out.append(esc_part(text[pos:m.start()]))
        if m.group('code') is not None:
            out.append(f'<code>{esc_part(m.group("code"))}</code>')
        else:
            url = m.group('url').rstrip('.,;:')
            while url.endswith(')') and url.count(')') > url.count('('):
                url = url[:-1].rstrip('.,;:')
            out.append(f'<a href="{html.escape(url)}" target="_blank" rel="noopener">{esc_part(url)}</a>')
            out.append(esc_part(m.group('url')[len(url):]))
        pos = m.end()
    out.append(esc_part(text[pos:]))
    return ''.join(out)


def esc_part(text):
    return html.escape(text, quote=False)


def list_item(value):
    m = re.match(r'\*\*([^*\n]+)\*\*(?=:)', value) if isinstance(value, str) else None
    return f'<strong>{esc_part(m.group(1))}</strong>' + inline(value[m.end():]) if m else inline(value)


def bullets(items, style='bullet', where=''):
    if style not in ('bullet', 'ordered'):
        raise LayoutError(f'{where}: unknown list style "{style}"')
    if not isinstance(items, list):
        raise LayoutError(f'{where}: expected a list')
    rows = []
    for item in items:
        if isinstance(item, list):  # a nested list belongs to the item before it
            if not rows:
                raise LayoutError(f'{where}: nested list without a parent item')
            rows[-1] += bullets(item, 'bullet', where)
        else:
            rows.append(list_item(item))
    tag = 'ol' if style == 'ordered' else 'ul'
    return f'<{tag} class="blist">' + ''.join(f'<li>{r}</li>' for r in rows) + f'</{tag}>'


def heading(level, text):
    tag = f'h{min(level, 6)}'
    cls = {2: 'sh1', 3: 'sh2', 4: 'sh3'}.get(level, 'sh4')
    return f'<{tag} class="{cls}">{esc(text)}</{tag}>'


def prose(text, cls='prose'):
    return f'<p class="{cls}">{inline(text)}</p>'


def code_block(text, lang):
    attr = f' data-lang="{html.escape(lang)}"' if lang else ''
    return f'<pre class="code"{attr}><code>{html.escape(text, quote=False)}</code></pre>'


def table_html(data, where):
    t = Fields(data, where)
    columns, rows = t.take('columns'), t.take('rows')
    t.close()
    if any(len(r) != len(columns) for r in rows):
        raise LayoutError(f'{where}: a row does not match the columns')
    head = ''.join(f'<th scope="col">{inline(c)}</th>' for c in columns)
    body = ''.join('<tr>' + ''.join(f'<td>{inline(c)}</td>' for c in r) + '</tr>' for r in rows)
    return f'<div class="tbl" tabindex="0"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def value_html(value, where):
    return bullets(value, 'bullet', where) if isinstance(value, list) else inline(value)


def pairs(rows):
    """rows of (label, html); an empty label leaves the text on its own."""
    return '<dl class="fields">' + ''.join(
        '<div>' + (f'<dt>{esc(k)}</dt>' if k else '') + f'<dd>{v}</dd></div>' for k, v in rows) + '</dl>'


def same(a, b):
    return str(a).strip().lower() == str(b).strip().lower()


def block(data, parent, where):
    b = Fields(data, where)
    kind = b.take('type')
    if kind == 'prose':
        out = prose(b.take('text'))
    elif kind == 'code':
        out = code_block(b.take('text'), b.take('lang'))
    elif kind == 'list':
        out = bullets(b.take('items'), b.take('style'), where)
    elif kind == 'table':
        out = table_html({'columns': b.take('columns'), 'rows': b.take('rows')}, where)
    elif kind == 'callout':
        variant = b.take('variant')
        if variant not in ('note', 'security'):
            raise LayoutError(f'{where}: unknown callout variant "{variant}"')
        out = (f'<aside class="callout {variant}"><div class="box-label">{esc(b.take("title"))}</div>'
               f'{prose(b.take("text"))}</aside>')
    elif kind == 'fields':
        b.take('id', None)
        out = subject_fields(b.take('subject'), b.take('entries'), parent, where)
    else:
        raise LayoutError(f'{where}: unknown block type "{kind}"')
    b.close()
    return out


def subject_fields(subject, entries, parent, where):
    rows = []
    for e in entries:
        e = Fields(e, where)
        name, value = e.take('label'), value_html(e.take('value'), where)
        e.close()
        # A lone entry named after its subject needs no second label.
        rows.append(('' if len(entries) == 1 and same(name, subject) else name, value))
    title = '' if same(subject, parent) else f'<p class="subject">{esc(subject)}</p>'
    return title + pairs(rows)


def blocks(items, parent, where):
    return [block(b, parent, f'{where} block {i}') for i, b in enumerate(items, 1)]


def part(data, level, where):
    """A heading with its blocks and nested parts."""
    p = Fields(data, where)
    title = p.take('heading')
    where = f'{where} > {title}'
    number = p.take('number', None)
    p.take('id')
    out = [heading(level, f'{number}. {title}' if number else title)]
    if 'description' in p:
        out.append(prose(p.take('description')))
    out += blocks(p.take('blocks', []), title, where)
    if 'table' in p:
        out.append(table_html(p.take('table'), where))
    for child in p.take('parts', []):
        out += part(child, level + 1, where)
    p.close()
    return out


def deliverable(data, level, where):
    d = Fields(data, where)
    if 'code' not in d:
        return part(data, level, where)
    title = d.take('heading')
    where = f'{where} > {title}'
    d.take('id')
    d.take('legacy', None)
    out = [heading(level, title), f'<p class="filename">{esc(d.take("filename"))}</p>', prose(d.take('description'))]
    if 'dependencies' in d:
        out.append(pairs([('Dependencies', bullets(d.take('dependencies'), 'bullet', where))]))
    out.append(code_block(d.take('code'), d.take('lang')))
    if 'notes' in d:
        out.append(pairs([('Notes', inline(d.take('notes')))]))
    d.close()
    return out


EXERCISE = [  # shown in this order, with these labels
    ('difficulty', 'Difficulty'), ('estimated_time', 'Estimated time'), ('time_estimate', 'Estimated time'),
    ('exercise_type', 'Type'), ('depends_on', 'Depends on'), ('dependencies', 'Dependencies'),
    ('scenario', 'Scenario'), ('objective', 'Objective'), ('description', 'Task'), ('inputs', 'Inputs'),
    ('template_fields', 'Template fields'), ('expected_pairings', 'Expected pairings'), ('questions', 'Questions'),
    ('steps', 'Steps'), ('success_criteria', 'Success criteria'), ('deliverable', 'Deliverable'),
    ('answers', 'Answers'), ('safety_note', 'Safety note'), ('note', 'Note'),
    ('security_deliverable', 'Security deliverable'), ('security_takeaway', 'Security takeaway'),
    ('security_note', 'Security note'), ('security_insight', 'Security insight')]


def exercise(data, level, where):
    x = Fields(data, where)
    if 'blocks' in x or 'parts' in x:
        return part(data, level, where)
    title = x.take('heading')
    where = f'{where} > {title}'
    x.take('id')
    rows = []
    for key, name in EXERCISE:
        if key not in x:
            continue
        value = x.take(key)
        if key == 'exercise_type':
            value = label(value)
        if isinstance(value, list) and value and isinstance(value[0], dict):
            columns = list(value[0])
            if any(list(r) != columns for r in value):
                raise LayoutError(f'{where}: rows of "{key}" differ')
            shown = table_html({'columns': [label(c) for c in columns], 'rows': [list(r.values()) for r in value]}, where)
        elif isinstance(value, list):
            shown = bullets(value, 'ordered' if key == 'steps' else 'bullet', where)
        else:
            shown = inline(value)
        rows.append((name, shown))
    x.close()
    return [heading(level, title), pairs(rows)]


def groups(data, where):
    out = []
    for key, items in data.items():
        if len(data) > 1:
            out.append(f'<div class="group">{esc(label(key))}</div>')
        out.append(bullets(items, 'bullet', where))
    return out


def objectives(data, where):
    d = Fields(data, where)
    intro, body = d.take('intro', None), groups(d.take('groups'), where)
    d.close()
    return (['<div class="box objectives"><div class="box-label">Learning objectives</div>']
            + ([prose(intro, 'small')] if intro else []) + body + ['</div>'])


def prerequisites(data, where):
    out = [heading(2, 'Prerequisites')]
    if isinstance(data, list):
        return out + [bullets(data, 'bullet', where)]
    d = Fields(data, where)
    body = groups(d.take('groups'), where)
    d.close()
    return out + body


def summary(data, where):
    s = Fields(data, where)
    out = [heading(2, 'Section summary')]
    if 'compact' in s:
        out.append(prose(s.take('compact')))
    if 'key_takeaways' in s:
        out.append(heading(3, 'Key takeaways'))
        k = s.take('key_takeaways')
        if isinstance(k, list):
            out.append(bullets(k, 'bullet', where))
        elif 'items' in k:
            k = Fields(k, where)
            out.append(bullets(k.take('items'), k.take('style'), where))
            k.close()
        else:
            out += groups(k, where)
    if 'key_terms' in s:
        rows = []
        for t in s.take('key_terms'):
            t = Fields(t, where)
            rows.append((t.take('term'), inline(t.take('definition'))))
            t.close()
        out += [heading(3, 'Key terms'), pairs(rows)]
    s.close()
    return out


LINK_HEAD = ('chapter', 'section', 'sections', 'ref', 'title')
LINK_BODY = ('authors', 'author', 'concept', 'reason', 'link', 'usage', 'note', 'url')


def connection_item(data, where):
    c = Fields(data, where)
    head, body = [], []
    for key in LINK_HEAD:
        if key in c:
            v = c.take(key)
            v = ', '.join(map(str, v)) if isinstance(v, list) else v
            head.append(f'Chapter {v}' if key == 'chapter' else str(v))
    for key in LINK_BODY:
        if key in c:
            body.append(inline(c.take(key)))
    c.close()
    if not head:
        raise LayoutError(f'{where}: a connection without a name')
    return f'<strong>{esc(" · ".join(head))}</strong>' + ''.join(f'<br>{b}' for b in body)


def connection_value(value, level, where):
    if isinstance(value, str):
        return [prose(value)]
    if isinstance(value, list):
        rows = [connection_item(v, where) if isinstance(v, dict) else inline(v) for v in value]
        return ['<ul class="blist">' + ''.join(f'<li>{r}</li>' for r in rows) + '</ul>']
    if 'type' in value:
        return [block(value, None, where)]
    if 'title' in value:
        return ['<ul class="blist"><li>' + connection_item(value, where) + '</li></ul>']
    out = []
    for key, v in value.items():
        out.append(heading(level, label(key)))
        out += connection_value(v, level + 1, f'{where}.{key}')
    return out


def connections(data, where):
    out = [heading(2, 'Connections')]
    for key, value in data.items():
        if not (isinstance(value, dict) and 'type' in value):
            out.append(heading(3, label(key)))
        out += connection_value(value, 4, f'{where}.{key}')
    return out


def next_box(data, sid, known, where):
    n = Fields(data, where)
    kind, target, title, text = n.take('kind'), n.take('target', None), n.take('title', None), n.take('summary')
    n.close()
    link = None
    if target is not None:
        nums = [int(x) for x in re.findall(r'\d+', str(target))]
        chapter = int(sid[1:3])
        if kind == 'section':
            nums = nums if len(nums) == 2 else [chapter] + nums
        elif kind == 'chapter':
            nums = nums[:1] + [1]
        elif kind == 'part':  # parts follow each other, so the next part starts at the next chapter
            nums = [chapter + 1, 1]
        else:
            raise LayoutError(f'{where}: unknown kind "{kind}"')
        link = 's%02d_%02d' % tuple(nums)
        if link not in known:
            raise LayoutError(f'{where}: target "{target}" is not a section')
    out = ['<div class="box next"><div class="box-label">Next</div>']
    if title:
        out.append(f'<p class="subject">{esc(title)}</p>')
    out.append(prose(text, 'small'))
    if link:
        name = f'{int(link[1:3])}.{link[4:]}'
        out.append(f'<button class="start" onclick="load(\'{link}\')">Continue to {name} →</button>')
    return out + ['</div>']


def section_html(data, sid, known):
    d = Fields(data, sid)
    info = d.data['section_info']
    chapter, number = int(sid[1:3]), int(sid[4:])
    if (int(info['chapter']), int(info['section'])) != (chapter, number):
        raise LayoutError(f'{sid}: section_info does not match the file name')
    badge = f'Chapter {chapter} · Section {number}'
    if info.get('estimated_reading_time'):
        badge += f' · {esc(info["estimated_reading_time"])}'
    out = ['<article>', '<header class="sec-header">', f'<div class="badge">{badge}</div>',
           f'<h1>{esc(d.take("title"))}</h1>']
    tags = d.take('tags', [])
    if tags:
        out.append('<div class="tags">' + ''.join(f'<span class="tag">{esc(t)}</span>' for t in tags) + '</div>')
    out.append('</header>')
    for key in HIDDEN:
        d.take(key)
    for key in sorted(d.data, key=lambda k: k == 'next'):  # the order of the file, with "next" last
        value, where = d.take(key), f'{sid}.{key}'
        if key == 'lead':
            out.append(prose(value, 'prose lead'))
        elif key in ('overview', 'prose_content'):
            for p in value:
                out += part(p, 2, where)
        elif key == 'learning_objectives':
            out += objectives(value, where)
        elif key == 'prerequisites':
            out += prerequisites(value, where)
        elif key in ('reference_materials', 'deliverables', 'exercises'):
            if value:
                out.append(heading(2, label(key)))
            render = {'reference_materials': part, 'deliverables': deliverable, 'exercises': exercise}[key]
            for p in value:
                out += render(p, 3, where)
        elif key == 'artifacts':
            out.append(heading(2, 'Artifacts'))
            out += blocks(value, None, where)
        elif key == 'common_mistakes':
            out.append(heading(2, 'Common mistakes'))
            for m in value:
                m = Fields(m, where)
                m.take('id')
                subject = m.take('subject')
                out += [heading(3, subject), subject_fields(subject, m.take('entries'), subject, where)]
                m.close()
        elif key == 'section_summary':
            out += summary(value, where)
        elif key == 'connections':
            out += connections(value, where)
        elif key == 'next':
            out += next_box(value, sid, known, where)
        else:
            raise LayoutError(f'{sid}: unknown field "{key}"')
    out.append('</article>')
    return '\n'.join(out) + '\n'


def load(path):
    with open(path, encoding='utf-8') as fh:
        return yaml.load(fh, getattr(yaml, 'CSafeLoader', yaml.SafeLoader))


def chapter_title(src, chapter):
    title = str(load(os.path.join(src, 'book', f'chapter_{chapter:02d}_index.yaml'))['title'])
    return re.sub(r'^Chapter \d+:\s*|\s+-\s+Index$', '', title)


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    src = sys.argv[1]
    files = {}
    for path in sorted(glob.glob(os.path.join(src, 'book', 'section_*.yaml'))):
        m = re.match(r'section_(\d+)_(\d+)_', os.path.basename(path))
        files[f's{int(m.group(1)):02d}_{int(m.group(2)):02d}'] = path
    if not files:
        sys.exit(f'no section files in {src}/book')

    pages, toc = {}, {}
    for sid, path in files.items():
        data = load(path)
        try:
            pages[sid] = section_html(data, sid, files)
        except LayoutError as err:
            sys.exit(f'{os.path.basename(path)}: {err}')
        toc.setdefault(int(sid[1:3]), []).append(
            {'sec': int(sid[4:]), 'title': str(data['title']), 'sid': sid, 'file': os.path.basename(path)})
    toc_list = [{'num': c, 'title': chapter_title(src, c), 'sections': s} for c, s in sorted(toc.items())]

    idx_path = os.path.join(SITE, 'index.html')
    with open(idx_path, encoding='utf-8') as fh:
        page = fh.read()
    toc_js = 'const TOC=' + json.dumps(toc_list, ensure_ascii=False).replace('</', '<\\/') + ';'
    page, n = re.subn(r'^const TOC=.*$', lambda m: toc_js, page, count=1, flags=re.M)
    if n != 1:
        sys.exit('book/index.html has no table of contents line')
    page = re.sub(r'\d+ sections', f'{len(pages)} sections', page)
    page = re.sub(r'\d+ chapters', f'{len(toc_list)} chapters', page)

    out_dir = os.path.join(SITE, 'sections')
    new_dir = tempfile.mkdtemp(prefix='.sections-', dir=SITE)
    os.chmod(new_dir, 0o755)
    for sid, text in pages.items():
        with open(os.path.join(new_dir, sid + '.html'), 'w', encoding='utf-8') as fh:
            fh.write(text)
    shutil.rmtree(out_dir, ignore_errors=True)
    os.rename(new_dir, out_dir)
    with open(idx_path, 'w', encoding='utf-8') as fh:
        fh.write(page)
    print(f'{len(pages)} sections in {len(toc_list)} chapters')


if __name__ == '__main__':
    main()
