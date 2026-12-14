import type {Element, ElementContent, Root, Text} from 'hast';

function block(tagName: string, className: string, children: ElementContent[]): Element {
    return {type: 'element', tagName, properties: {className: [className]}, children};
}

function isStamp(node: Element | undefined) {
    if (node?.tagName !== 'p' || node.children.length !== 1) return false;
    const child = node.children[0];
    const text = child.type === 'element' && child.tagName === 'a' && child.children.length === 1
        ? child.children[0] : child;
    return text.type === 'text' && /^(?:\d{2}:)?\d{2}:\d{2}$/.test(text.value);
}

function chapter(heading: Element, nodes: (Element | Text)[]): Element {
    const title = block('div', 'vn-title', [heading]);
    const first = nodes.findIndex(n => n.type === 'element');
    const stamp = nodes[first];
    if (stamp?.type === 'element' && isStamp(stamp)) {
        title.children.push(...nodes.slice(0, first), block('div', 'vn-stamp', [stamp]));
        nodes.splice(0, first + 1);
    }
    let tail = nodes.length - 1;
    while (tail >= 0 && nodes[tail].type === 'text') tail--;
    const last = nodes[tail];
    const image = last?.type === 'element' && last.tagName === 'p' && last.children.length === 1 ? last.children[0] : null;
    const body = block('div', 'vn-body', nodes);
    const section = block('section', 'vn-topic', [title, body]);
    if (image?.type === 'element' && image.tagName === 'img') {
        nodes.splice(tail, 1);
        const summary = block('summary', 'vn-preview', [image]);
        summary.properties.title = '展开或收起原视频截图';
        section.children.push(block('details', 'vn-frame', [summary]));
    }
    return section;
}

// Group already sanitized nodes without changing the text order used by annotations.
export const rehypeVideoNote = () => (tree: Root) => {
    if (tree.children.some(n => n.type !== 'element' && !(n.type === 'text' && !n.value.trim()))) return;
    // Range.toString() counts the original newlines when computing annotation offsets.
    const nodes = tree.children.filter((n): n is Element | Text => n.type === 'element' || n.type === 'text');
    const headings = nodes.flatMap((n, i) => n.type === 'element' && n.tagName === 'h2' ? [i] : []);
    if (!headings.length) return;
    const output = nodes.slice(0, headings[0]);
    const intro = output.filter((n): n is Element => n.type === 'element');
    const source = intro[0];
    const link = source?.children[0];
    if (intro.length === 1 && source.tagName === 'p' && source.children.length === 1 &&
        link?.type === 'element' && link.tagName === 'a' && link.children[0]?.type === 'text' &&
        link.children[0].value === '原视频') {
        output[output.indexOf(source)] = block('div', 'vn-source', [source]);
    }
    headings.forEach((index, i) => {
        const heading = nodes[index];
        if (heading.type !== 'element') return;
        const section = chapter(heading, nodes.slice(index + 1, headings[i + 1]));
        if (i === 0 && heading.children[0]?.type === 'text' && heading.children[0].value === '速读') {
            section.properties.className = ['vn-lead'];
        }
        output.push(section);
    });
    tree.children = output;
};
