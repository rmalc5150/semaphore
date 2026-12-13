"""Render Mermaid workflow diagrams from the same configurations the runner uses."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
from textwrap import wrap
from xml.etree import ElementTree

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from forecast_configurations import load_configurations
from forecast_workflow import Workflow

RENDERER_SHA256 = 'd0830a6c05546e9edb8fe20a8f545f3e0dc7c4c3134d584bad9c13a99d7a71e0'
# Mermaid's theme parser takes hex colors. These are the sRGB Tailwind swatches.
COLORS = (('#1d293d', '#90a1b9'), ('#0f172b', '#90a1b9'), ('#314158', '#cad5e2'), ('#1d293d', '#cad5e2'))


def quote(text):
    return ''.join(f'#{ord(char)};' if char in '#&<>"|{}' else char for char in str(text))


def mermaid(configuration):
    workflow = configuration['workflow']
    Workflow(workflow)
    lines = ['flowchart TB']
    for stage, spec in workflow['stages'].items():
        name = '<br/>'.join(quote(line) for line in wrap(spec['name'], 30, break_long_words=False))
        lines.append(f'    {stage}("{name}")')
    for edge in workflow['connections']:
        source, target = edge[:2]
        label = quote(edge[2]) if len(edge) > 2 else None
        operator = '-.->' if len(edge) > 3 else '-->'
        lines.append(f'    {source} {operator}{f"|{label}|" if label else ""} {target}')
    for index, group in enumerate(workflow['groups']):
        fill, stroke = COLORS[index % len(COLORS)]
        lines.extend([f'    classDef lane{index} fill:{fill},stroke:{stroke},color:#f1f5f9,stroke-width:1px;',
                      f'    class {",".join(group["stages"])} lane{index};'])
    return '\n'.join(lines) + '\n'


def validate_svg(svg, spec):
    tree = ElementTree.fromstring(svg)
    if tree.tag.rsplit('}', 1)[-1] != 'svg':
        raise ValueError('Renderer returned an invalid SVG root')
    nodes, edges = 0, 0
    for element in tree.iter():
        if element.tag.rsplit('}', 1)[-1] in {'script', 'foreignObject', 'image', 'iframe'}:
            raise ValueError('Unexpected active or embedded element in the SVG')
        classes = element.get('class', '').split()
        nodes += 'node' in classes
        edges += 'flowchart-link' in classes
    if (nodes, edges) != (len(spec['stages']), len(spec['connections'])):
        raise ValueError(f'Diagram has {nodes} nodes and {edges} edges')
    coords = re.split(r'[ ,]+', tree.get('viewBox', ''))
    if len(coords) != 4:
        raise ValueError('Diagram has no view box')
    return round(float(coords[2])), round(float(coords[3]))


def render(library, output):
    from playwright.sync_api import sync_playwright

    if hashlib.sha256(library.read_bytes()).hexdigest() != RENDERER_SHA256:
        raise ValueError('Mermaid bundle checksum differs from the pinned build dependency')
    _, configurations = load_configurations()
    output.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.route('**/*', lambda route: route.abort())
        page.set_content('<main id="render-target"></main>')
        page.add_script_tag(path=str(library))
        page.evaluate('''() => mermaid.initialize({startOnLoad:false, securityLevel:'strict', htmlLabels:false,
            theme:'base', themeVariables:{fontFamily:'system-ui, sans-serif', fontSize:'15px', lineColor:'#90a1b9',
            edgeLabelBackground:'#1d293d', textColor:'#f1f5f9', background:'#020618'},
            flowchart:{htmlLabels:false, curve:'basis', nodeSpacing:34, rankSpacing:42, padding:12}})''')
        for configuration in configurations.values():
            key = f'{configuration["id"]}-r{configuration["revision"]}'
            source = mermaid(configuration)
            svg = page.evaluate('''async ({key, source}) => {
                document.querySelector('#render-target').replaceChildren();
                const result = await mermaid.render(`workflow-${key}`, source, document.querySelector('#render-target'));
                return result.svg;
            }''', {'key': key, 'source': source})
            width, height = validate_svg(svg, configuration['workflow'])
            nodes = page.evaluate('''svg => {
                const target = document.querySelector('#render-target');
                target.innerHTML = svg;
                const diagram = target.querySelector('svg');
                const box = diagram.getBoundingClientRect();
                return [...diagram.querySelectorAll('g.node')].map(node => {
                    const bounds = node.getBoundingClientRect();
                    const id = node.id.match(/^flowchart-(.+)-\\d+$/)[1];
                    return {id, bounds:[(bounds.left-box.left)/box.width,(bounds.top-box.top)/box.height,
                        (bounds.right-box.left)/box.width,(bounds.bottom-box.top)/box.height]};
                });
            }''', svg)
            if {node['id'] for node in nodes} != configuration['workflow']['stages'].keys():
                raise ValueError('Clickable node map does not match the stage IDs')
            # Mermaid sets width to 100%. Intrinsic dimensions support browser zoom and standalone viewing.
            svg = re.sub(r'(<svg\b[^>]*?)\bwidth="100%"', rf'\g<1>width="{width}" height="{height}"', svg, count=1)
            svg = re.sub(r'(<svg\b[^>]*?)style="max-width: [^"]+"', r'\g<1>', svg, count=1)
            stem = output / f'{key}-{configuration["fingerprint"][:12]}'
            stem.with_suffix('.mmd').write_text(source)
            stem.with_suffix('.svg').write_text(svg)
            stem.with_suffix('.nodes.json').write_text(json.dumps(nodes)+'\n')
            print(f'{configuration["key"]} rendered at {width}×{height}', flush=True)
        browser.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mermaid_bundle', type=Path)
    parser.add_argument('--output', type=Path, default=HERE / 'diagrams')
    args = parser.parse_args()
    render(args.mermaid_bundle.resolve(), args.output)
