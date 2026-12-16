import assert from 'node:assert/strict';
import test from 'node:test';
import {createElement} from 'react';
import {renderToStaticMarkup} from 'react-dom/server';
import ReactMarkdown from 'react-markdown';
import rehypeRaw from 'rehype-raw';
import rehypeSanitize from 'rehype-sanitize';
import {rehypeVideoNote} from './videoNoteLayout.ts';

test('video layout preserves selection offsets for repeated text across chapters', () => {
    const content = [
        '[原视频](https://example.org)', '## 速读', '销售额很高',
        '## 计算', '[00:01](https://example.org?t=1)', '销售额很高', '![图](/img)',
        '## 汇总', '00:10', '销售额很高',
    ].join('\n\n');
    const render = (video: boolean) => renderToStaticMarkup(createElement(ReactMarkdown, {
        children: content,
        rehypePlugins: [rehypeRaw, rehypeSanitize, ...(video ? [rehypeVideoNote] : [])],
    }));
    const text = (html: string) => html.replace(/<[^>]*>/g, '');
    const layout = render(true);
    assert.equal(text(layout), text(render(false)));
    assert.equal(text(layout).indexOf('销售额很高', text(layout).indexOf('计算')),
        '原视频 速读 销售额很高 计算 00:01 '.length);
    assert.equal(layout.match(/class="vn-stamp"/g)?.length, 2);
    assert.match(layout, /<details class="vn-frame"/);
    assert.match(layout, /class="vn-source"/);
});

test('精读保留图片顺序、回看地址和批注文本，编辑后结构不全仍展示全部内容', () => {
    const content = [
        '## 图文精读', '![截图](/first)', '**对比** [00:19](https://example.org?t=19)', '观察变化',
        '![截图](/second)', '**结果** 01:02:03', '查看结果',
    ].join('\n\n');
    const render = (value: string, video = true) => renderToStaticMarkup(createElement(ReactMarkdown, {
        children: value, rehypePlugins: [rehypeRaw, rehypeSanitize, ...(video ? [rehypeVideoNote] : [])],
    }));
    const layout = render(content);
    assert.equal(layout.replace(/<[^>]*>/g, ''), render(content, false).replace(/<[^>]*>/g, ''));
    assert.match(layout, /data-time="00:19"/);
    assert.match(layout, /data-time="01:02:03"/);
    assert.match(layout, /href="https:\/\/example.org\?t=19"/);
    assert.ok(layout.indexOf('/first') < layout.indexOf('/second'));
    const edited = render(content + '\n\n手写补充');
    assert.doesNotMatch(edited, /vn-gallery/);
    assert.match(edited, /手写补充/);
});

test('章节内的精读只关联当前章节且不改变文本偏移', () => {
    const content = ['## 速读', '先看结论', '## 案例', '01:01:00', '原理',
        '**图文精读**', '![操作](/frame)', '**执行** 01:01:12', '保留操作细节', '## 例外', '01:03:00', '结束',
    ].join('\n\n');
    const render = (video: boolean) => renderToStaticMarkup(createElement(ReactMarkdown, {
        children: content, rehypePlugins: video ? [rehypeVideoNote] : [],
    }));
    const html = render(true);
    assert.match(html, /data-time="01:01:12"/);
    assert.equal(html.replace(/<[^>]*>/g, ''), render(false).replace(/<[^>]*>/g, ''));
    assert.ok(html.indexOf('</figure>') < html.indexOf('例外'));
});

test('语义章节按内容自动归类并保持批注文本偏移不变', () => {
    const content = [
        '[原视频](https://example.org)',
        '## 速读',
        '一句话结论。',
        '- **核心** 要点',
        '## 工作原理解析',
        '00:05',
        '```mermaid\nflowchart LR\nA --> B\n```',
        '## 快速上手代码',
        '00:20',
        '```python\nprint("ok")\n```',
        '## 方案指标对比',
        '00:40',
        '```chart\ntype: bar\ntitle: 对比\nA, 1\nB, 2\nC, 3\n```',
        '## 注意事项与适用边界',
        '00:55',
        '显存至少需要 8GB。',
    ].join('\n\n');
    const render = (video: boolean) => renderToStaticMarkup(createElement(ReactMarkdown, {
        children: content,
        rehypePlugins: [rehypeRaw, rehypeSanitize, ...(video ? [rehypeVideoNote] : [])],
    }));
    const html = render(true);
    assert.equal(html.replace(/<[^>]*>/g, ''), render(false).replace(/<[^>]*>/g, ''));
    assert.match(html, /class="vn-lead"/);
    assert.match(html, /data-kind="concept"/);
    assert.match(html, /data-kind="practice"/);
    assert.match(html, /data-kind="comparison"/);
    assert.match(html, /data-kind="insight"/);
});
