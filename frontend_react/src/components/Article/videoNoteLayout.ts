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
    const marker = nodes.findIndex(n => {
        if (n.type !== 'element' || n.tagName !== 'p' || n.children.length !== 1) return false;
        const first = n.children[0];
        return first.type === 'element' && first.tagName === 'strong' &&
            first.children[0]?.type === 'text' && first.children[0].value === '图文精读';
    });
    if (marker >= 0) {
        const slides = gallery(nodes.slice(marker + 1));
        if (slides) return block('section', 'vn-topic', [title,
            block('div', 'vn-body', nodes.slice(0, marker)), nodes[marker], slides]);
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
        const body = nodes.slice(index + 1, headings[i + 1]);
        if (heading.children[0]?.type === 'text' && heading.children[0].value === '图文精读') {
            const slides = gallery(body);
            if (slides) {
                output.push(block('div', 'vn-title', [heading]), slides);
                return;
            }
        }
        const section = chapter(heading, body);
        if (i === 0 && heading.children[0]?.type === 'text' && heading.children[0].value === '速读') {
            section.properties.className = ['vn-lead'];
        }
        output.push(section);
    });
    tree.children = output;
};

// One editable slide consists of an image, a bold title with playback time and a paragraph.
// Leave manually changed structures in normal document flow rather than hiding unmatched text.
function gallery(nodes: (Element | Text)[]): Element | undefined {
    const indices = nodes.flatMap((node, i) => node.type === 'element' ? [i] : []);
    if (!indices.length || indices.length % 3) return;
    const slides: Element[] = [];
    for (let i = 0; i < indices.length; i += 3) {
        const [picture, title, caption] = indices.slice(i, i + 3).map(index => nodes[index] as Element);
        const image = picture.children[0];
        const last = title.children[title.children.length - 1];
        const stamp = last?.type === 'element' && last.tagName === 'a' ? last.children[0] : last;
        if (picture.tagName !== 'p' || picture.children.length !== 1 || image?.type !== 'element' ||
            image.tagName !== 'img' || title.tagName !== 'p' || caption.tagName !== 'p' ||
            stamp?.type !== 'text' || !/^(?:\d{2}:)?\d{2}:\d{2}$/.test(stamp.value.trim())) return;
        const slide = block('figure', 'vn-slide', nodes.slice(i ? indices[i] : 0, indices[i + 3]));
        slide.properties['data-time'] = stamp.value.trim();
        slides.push(slide);
    }
    return block('section', 'vn-gallery', slides);
}
