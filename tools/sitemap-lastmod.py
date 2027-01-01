#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""يضيف/يحدّث <lastmod> في خريطة الموقع من تاريخ آخر تعديل حقيقي في git.

ليه: GitHub Pages بيرجّع `Last-Modified` = وقت آخر نشر للموقع كله، مش تاريخ الملف.
فجوجل بتشوف «كل حاجة اتغيّرت النهاردة» كل مرة، وده كذب بيعلّمها تتجاهل lastmod.

القاعدة: lastmod = `git log -1 --format=%cI -- <file>`. لو الملف ما اتعدّلش، التاريخ
ما بيتغيّرش — وده اللي بيدّي جوجل ثقة في الخريطة.

الاستخدام:
    python3 tools/sitemap-lastmod.py --base https://qalabi.github.io/masar/            # معاينة
    python3 tools/sitemap-lastmod.py --base https://qalabi.github.io/masar/ --apply    # كتابة
"""
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def git_date(path):
    try:
        out = subprocess.run(['git', 'log', '-1', '--format=%cI', '--', path],
                             cwd=ROOT, capture_output=True, text=True, timeout=30)
        return out.stdout.strip() or None
    except Exception:  # noqa: BLE001
        return None


def url_to_file(url, base):
    rel = url[len(base):] if url.startswith(base) else url
    rel = rel.split('?')[0].split('#')[0]
    if rel in ('', '/'):
        rel = 'index.html'
    elif rel.endswith('/'):
        rel += 'index.html'
    elif '.' not in os.path.basename(rel):
        rel = rel.rstrip('/') + '/index.html'
    return rel


def main():
    args = sys.argv[1:]
    base = args[args.index('--base') + 1] if '--base' in args else None
    sm = args[args.index('--sitemap') + 1] if '--sitemap' in args else 'sitemap.xml'
    apply = '--apply' in args
    path = os.path.join(ROOT, sm)
    xml = open(path, encoding='utf-8').read()
    if not base:
        m0 = re.search(r'<loc>([^<]+)</loc>', xml)
        if not m0:
            print('مفيش <loc> — مش عارف الأساس')
            return 2
        u = m0.group(1)
        base = u[:u.rfind('/') + 1] if not u.endswith('/') else u

    added = updated = missing = same = 0
    missing_files = []

    def rep(m):
        nonlocal added, updated, missing, same
        loc = m.group(1)
        block = m.group(0)
        f = url_to_file(loc, base)
        if not os.path.exists(os.path.join(ROOT, f)):
            missing += 1
            missing_files.append(f)
            return block
        d = git_date(f)
        if not d:
            missing += 1
            missing_files.append(f + ' (مفيش تاريخ)')
            return block
        existing = re.search(r'<lastmod>([^<]*)</lastmod>', block)
        if existing:
            if existing.group(1).strip() == d:
                same += 1
                return block
            updated += 1
            return block.replace(existing.group(0), '<lastmod>%s</lastmod>' % d)
        added += 1
        return block.replace('</loc>', '</loc><lastmod>%s</lastmod>' % d, 1)

    new = re.sub(r'<url>\s*<loc>([^<]+)</loc>.*?</url>', rep, xml, flags=re.S)
    print('اتضاف: %d · اتحدّث: %d · زي ما هو: %d · ملفات مش موجودة: %d'
          % (added, updated, same, missing))
    for f in missing_files[:10]:
        print('   مش موجود:', f)
    if apply and new != xml:
        open(path, 'w', encoding='utf-8').write(new)
        print('اتكتب:', sm)
    elif new != xml:
        print('(معاينة — استخدم --apply)')
    else:
        print('مفيش تغيير')
    return 0


if __name__ == '__main__':
    sys.exit(main())
