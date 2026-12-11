import assert from 'node:assert/strict';
import {after, test} from 'node:test';
import {setupServer} from 'msw/node';
import {localHandlers, unhandledLocalApi} from '../local.ts';
import {quantState, resetQuantStateForTests} from './state.ts';
import type {ResourceCompressionResult, ResourceListResponse, ResourceUploadResponse} from '../../types/api/resources.ts';

Object.defineProperty(globalThis, 'location', {value: new URL('http://localhost/?mockState=sample'), configurable: true});
const server = setupServer(...localHandlers, unhandledLocalApi);
server.listen({onUnhandledRequest: 'error'});
after(() => server.close());

const headers = {Authorization: 'Token local-demo-token'};
const fetchApi = (path: string, init?: RequestInit) => fetch(`http://localhost/api/${path}`, init);
const json = async <T>(response: Response): Promise<T> => (await response.json()).data as T;

test('quant image upload, preview, compression, filtering and downloads use local handlers', async () => {
    resetQuantStateForTests();
    const form = new FormData();
    form.set('source_type', 'quant');
    form.set('file', new File([new Uint8Array(1024)], 'quant-photo.PNG', {type: 'image/png'}));
    const uploaded = await json<ResourceUploadResponse>(await fetchApi('resource/upload', {method: 'POST', headers, body: form}));
    const state = quantState();
    const entry = state.entries[0];
    entry.attachments.push({...entry.attachments[0], id: 'image-reference', assetId: uploaded.id, name: uploaded.name});

    const list = async (query = '') => json<ResourceListResponse>(await fetchApi(`resource/list?searchQuery=quant-photo${query}`, {headers}));
    const before = (await list('&uncompressed=true')).list[0];
    assert.equal(before.canCompress, true);
    assert.equal(before.sourceQuant?.id, entry.id);
    assert.equal((await fetchApi(`resource/view/${uploaded.id}`, {headers})).status, 200);
    const unauthenticated = await fetchApi(`resource/compress/${uploaded.id}`, {method: 'POST'});
    assert.equal(unauthenticated.status, 403);
    const result = await json<ResourceCompressionResult>(await fetchApi(`resource/compress/${uploaded.id}`, {method: 'POST', headers}));
    assert.equal(result.status, 'compressed');
    assert.equal((await list('&uncompressed=true')).total, 0);
    const afterRow = (await list()).list[0];
    assert.equal(afterRow.name, 'quant-photo.webp');
    assert.equal(afterRow.compression?.originalSize, 1024);
    assert.equal(afterRow.canCompress, false);
    const attachment = entry.attachments[entry.attachments.length - 1];
    assert.equal(attachment.name, afterRow.name);
    assert.equal(attachment.fileSize, afterRow.size);
    for (const action of ['view', 'download']) {
        const response = await fetchApi(`resource/${action}/${uploaded.id}`, {headers});
        assert.equal(response.headers.get('Content-Type'), 'image/webp');
        assert.equal((await response.arrayBuffer()).byteLength, afterRow.size);
    }
    const repeat = await json<ResourceCompressionResult>(await fetchApi(`resource/compress/${uploaded.id}`, {method: 'POST', headers}));
    assert.equal(repeat.status, 'already_compressed');
    const unsupported = await json<ResourceCompressionResult>(await fetchApi('resource/compress/local-quant-script', {method: 'POST', headers}));
    assert.equal(unsupported.status, 'skipped');
    assert.equal((await fetchApi('resource/compress/unknown', {method: 'POST', headers})).status, 404);
});

test('local compression supports slow, error and empty scenarios without backend fallback', async () => {
    resetQuantStateForTests();
    Object.defineProperty(globalThis, 'location', {value: new URL('http://localhost/?mockState=compression-slow'), configurable: true});
    quantState().assets.push({id: 'slow-photo', name: 'slow.jpg', type: 'image', mimeType: 'image/jpeg', size: 1000, text: ''});
    const pending = fetchApi('resource/compress/slow-photo', {method: 'POST', headers});
    assert.equal(await Promise.race([pending.then(() => 'done'), new Promise(resolve => setTimeout(() => resolve('pending'), 100))]), 'pending');
    assert.equal((await json<ResourceCompressionResult>(await pending)).status, 'compressed');

    Object.defineProperty(globalThis, 'location', {value: new URL('http://localhost/?mockState=compression-error'), configurable: true});
    assert.equal((await fetchApi('resource/compress/slow-photo', {method: 'POST', headers})).status, 503);
    Object.defineProperty(globalThis, 'location', {value: new URL('http://localhost/?mockState=empty'), configurable: true});
    assert.equal((await fetchApi('resource/compress/slow-photo', {method: 'POST', headers})).status, 404);
});
