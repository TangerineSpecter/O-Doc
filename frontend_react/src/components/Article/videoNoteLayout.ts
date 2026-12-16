import type {Element, ElementContent, Root, Text} from 'hast';

type ChapterKind = 'concept' | 'practice' | 'comparison' | 'insight';

const KIND_LABELS: Record<ChapterKind, string> = {
    concept: '原理与解析',
    practice: '实操与步骤',
    comparison: '对比与数据',
    insight: '结论与边界',
};

const COMPARISON_HEADING_RE = /对比|比较|评测|基准|选型|差异|取舍|性能|参数|指标/;
const PRACTICE_HEADING_RE = /部署|安装|配置|实操|操作|步骤|示例|代码|调用|上手|使用|命令|实践/;
const INSIGHT_HEADING_RE = /总结|结论|避坑|注意|局限|限制|边界|适用|建议|思考|复盘|延伸/;

function block(tagName: string, className: string, children: ElementContent[]): Element {
    return {type: 'element', tagName, properties: {className: [className]}, children};
}

function textOf(node: ElementContent): string {
    if (node.type === 'text') return node.value;
    if (node.type === 'element') return node.children.map(textOf).join('');
    return '';
}

function classList(node: Element): string[] {
    const raw = node.properties?.className;
    if (Array.isArray(raw)) return raw.map(String);
    return typeof raw === 'string' ? raw.split(/\s+/) : [];
}

function inspectBody(nodes: (Element | Text)[]) {
    const flags = {table: false, chart: false, mermaid: false, code: false, steps: false, callout: false};
    const visit = (node: ElementContent) => {
        if (node.type !== 'element') return;
        if (node.tagName === 'table') flags.table = true;
        if (node.tagName === 'ol') flags.steps = true;
        if (node.tagName === 'blockquote') {
            const variant = String(node.properties?.['data-quote-variant'] || node.properties?.dataQuoteVariant || '');
            if (['warning', 'danger', 'takeaway'].includes(variant)) flags.callout = true;
        }
        if (node.tagName === 'pre') {
            const codeChild = node.children.find((c): c is Element => c.type === 'element' && c.tagName === 'code');
            const classes = codeChild ? classList(codeChild) : [];
            if (classes.includes('language-chart')) flags.chart = true;
            else if (classes.includes('language-mermaid')) flags.mermaid = true;
            else flags.code = true;
            return;
        }
        node.children.forEach(visit);
    };
    nodes.forEach(visit);
    return flags;
}

function classifyChapter(heading: Element, bodyNodes: (Element | Text)[]): ChapterKind {
    const title = textOf(heading);
    const flags = inspectBody(bodyNodes);
    if (flags.table || flags.chart || (COMPARISON_HEADING_RE.test(title) && !flags.code && !flags.steps)) {
        return 'comparison';
    }
    if (flags.code || flags.steps || PRACTICE_HEADING_RE.test(title)) {
        return 'practice';
    }
    if ((flags.callout && !flags.mermaid) || INSIGHT_HEADING_RE.test(title)) {
        return 'insight';
    }
    return 'concept';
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
        const firstChild = n.children[0];
        return firstChild.type === 'element' && firstChild.tagName === 'strong' &&
            firstChild.children[0]?.type === 'text' && firstChild.children[0].value === '图文精读';
    });
    if (marker >= 0) {
        const slides = gallery(nodes.slice(marker + 1));
        if (slides) {
            const bodyNodes = nodes.slice(0, marker);
            const kind = classifyChapter(heading, bodyNodes);
            const section = block('section', 'vn-topic', [
                title,
                block('div', 'vn-body', bodyNodes),
                block('div', 'vn-visual-block', [nodes[marker], slides]),
            ]);
            section.properties['data-kind'] = kind;
            section.properties['data-kind-label'] = KIND_LABELS[kind];
            return section;
        }
    }
    let tail = nodes.length - 1;
    while (tail >= 0 && nodes[tail].type === 'text') tail--;
    const last = nodes[tail];
    const image = last?.type === 'element' && last.tagName === 'p' && last.children.length === 1 ? last.children[0] : null;
    if (image?.type === 'element' && image.tagName === 'img') {
        nodes.splice(tail, 1);
    }
    const kind = classifyChapter(heading, nodes);
    const body = block('div', 'vn-body', nodes);
    const section = block('section', 'vn-topic', [title, body]);
    section.properties['data-kind'] = kind;
    section.properties['data-kind-label'] = KIND_LABELS[kind];
    if (image?.type === 'element' && image.tagName === 'img') {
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
                output.push(block('div', 'vn-title vn-gallery-heading', [heading]), slides);
                return;
            }
        }
        const section = chapter(heading, body);
        if (i === 0 && heading.children[0]?.type === 'text' && heading.children[0].value === '速读') {
            section.properties.className = ['vn-lead'];
            delete section.properties['data-kind'];
            delete section.properties['data-kind-label'];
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
