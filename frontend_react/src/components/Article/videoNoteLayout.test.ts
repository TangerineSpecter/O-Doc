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
