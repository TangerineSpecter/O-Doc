import assert from 'node:assert/strict';
import {test} from 'node:test';
import {resolveQuantResources} from './resources.ts';
import {resolveResourceCompression} from '../resourceCompression.ts';
import {quantState} from './state.ts';
import type {ResourceListResponse} from '../../types/api/resources.ts';

const headers = {Authorization: 'Token local-demo-token'};
const scenario = (value: string) => Object.defineProperty(globalThis, 'location', {
    value: new URL(`http://localhost/?mockState=${value}`), configurable: true,
});
const list = async (query = '') => await resolveQuantResources(
    new Request(`http://localhost/api/resource/list?uncompressed=true${query}`, {headers}),
) as ResourceListResponse;

test('local resource filter supports paging, sorting, compression, empty and error', async () => {
    scenario('sample');
    quantState().assets.push({id: 'unmarked-webp', name: 'unmarked.webp', type: 'image', mimeType: 'image/webp', size: 12, text: ''});
    quantState().assets.push({id: 'unmarked-document', name: 'unmarked.txt', type: 'document', mimeType: 'text/plain', size: 12, text: ''});
    const first = await list('&type=image&sort=-size&pageSize=1');
    const second = await list('&type=image&sort=-size&pageSize=1&page=2');
    assert.ok(first.total >= 2);
    assert.ok(first.hasMore);
    assert.ok(first.list[0].size >= second.list[0].size);
    assert.ok(first.list[0].canCompress);
    assert.equal((await list('&type=document&searchQuery=unmarked')).total, 1);
    assert.equal((await list('&type=image&searchQuery=unmarked')).total, 1);
    assert.equal((await list('&searchQuery=旅行作品')).total, 0);
    assert.ok((await list('&searchQuery=图片文集照片')).list.some(row => row.id === 'local-gallery-photo'));
    assert.equal((await list('&searchQuery=图片文集照片&excludeImageLibrary=true')).total, 0);
    assert.equal((await list('&searchQuery=重庆夜景&excludeImageLibrary=true')).total, 1);
    const before = await list('&searchQuery=河畔旅行');
    assert.equal(before.total, 1);
    await resolveResourceCompression(new Request('http://localhost/api/resource/compress/local-compression-river', {method: 'POST', headers}), false);
    assert.equal((await list('&searchQuery=河畔旅行')).total, 0);
    scenario('empty');
    assert.equal((await list()).total, 0);
    scenario('error');
    const error = await resolveQuantResources(new Request('http://localhost/api/resource/list?uncompressed=true', {headers})) as Response;
    assert.equal(error.status, 503);
});
