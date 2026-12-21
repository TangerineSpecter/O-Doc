import {readPhotoExifMetadata} from './photoExif';
import {gpsKey, boundCity, matches, possibleMatch} from './photoCities';
import type {GeoLocation, CityCandidate} from '../types/api/setting';

import assert from 'node:assert/strict';
import test from 'node:test';
import {
  advanceResizeQueue,
  classifyImageUploads,
  collectDroppedFiles,
  emptyResizeQueue,
  enqueueResizeItems,
  getProcessedImageOutput,
  getResizeDrawSource,
  imageExceedsUploadLimit,
  isImageUploadFile,
  resolvePhotoDropAction,
  resizeQueueProgress,
  takeCurrentResizeItem,
} from './imageUpload';

const config = { maxLongEdge: 2048, maxFileSizeMb: 10 };
const maxBytes = config.maxFileSizeMb * 1024 * 1024;

test('isImageUploadFile accepts Finder drops that have an empty MIME type', () => {
  assert.equal(isImageUploadFile(new File(['ok'], 'shot.png', { type: 'image/png' })), true);
  assert.equal(isImageUploadFile(new File(['ok'], 'shot.PNG', { type: '' })), true);
  assert.equal(isImageUploadFile(new File(['ok'], 'shot.jpg', { type: '' })), true);
  assert.equal(isImageUploadFile(new File(['no'], 'notes.txt', { type: '' })), false);
});

test('getProcessedImageOutput keeps PNG when Finder leaves MIME empty', () => {
  assert.deepEqual(getProcessedImageOutput(new File(['x'], 'shot.png', { type: 'image/png' })), {
    type: 'image/png',
    extension: 'png',
  });
  assert.deepEqual(getProcessedImageOutput(new File(['x'], 'shot.PNG', { type: '' })), {
    type: 'image/png',
    extension: 'png',
  });
  assert.deepEqual(getProcessedImageOutput(new File(['x'], 'shot.jpg', { type: '' })), {
    type: 'image/jpeg',
    extension: 'jpg',
  });
  assert.deepEqual(getProcessedImageOutput(new File(['x'], 'shot.jpg', { type: 'image/jpeg' })), {
    type: 'image/jpeg',
    extension: 'jpg',
  });
});

test('resolvePhotoDropAction prefers in-progress reorder over thumbnail file payloads', () => {
  const dropped = [new File(['x'], 'thumb.png', { type: 'image/png' })];
  assert.deepEqual(resolvePhotoDropAction(2, dropped), { type: 'reorder' });
  assert.deepEqual(resolvePhotoDropAction(null, dropped), { type: 'add', files: dropped });
  assert.deepEqual(resolvePhotoDropAction(null, []), { type: 'none' });
});

test('collectDroppedFiles keeps every dropped file, not just the first', () => {
  const files = [
    new File(['a'], 'a.png', { type: 'image/png' }),
    new File(['b'], 'b.png', { type: '' }),
    new File(['c'], 'c.jpg', { type: 'image/jpeg' }),
  ];
  const fromFilesOnly = collectDroppedFiles({ files });
  assert.deepEqual(fromFilesOnly.map(file => file.name), ['a.png', 'b.png', 'c.jpg']);

  const fromItems = collectDroppedFiles({
    files: files.slice(0, 1),
    items: files.map(file => ({ kind: 'file' as const, getAsFile: () => file })),
  });
  assert.deepEqual(fromItems.map(file => file.name), ['a.png', 'b.png', 'c.jpg']);
});

test('takeCurrentResizeItem only advances the matching current file once', () => {
  const queued = enqueueResizeItems(emptyResizeQueue<{ id: string; name: string }>(), [
    { id: 'one', name: 'a.png' },
    { id: 'two', name: 'b.png' },
    { id: 'three', name: 'c.png' },
  ]);

  const first = takeCurrentResizeItem(queued, 'one');
  assert.equal(first.item?.name, 'a.png');
  assert.deepEqual(first.next.items.map(item => item.name), ['b.png', 'c.png']);
  assert.deepEqual(resizeQueueProgress(first.next), { index: 2, total: 3 });

  const replay = takeCurrentResizeItem(first.next, 'one');
  assert.equal(replay.item, null);
  assert.deepEqual(replay.next.items.map(item => item.name), ['b.png', 'c.png']);

  const second = takeCurrentResizeItem(first.next, 'two');
  assert.equal(second.item?.name, 'b.png');
  assert.deepEqual(second.next.items.map(item => item.name), ['c.png']);
  assert.deepEqual(resizeQueueProgress(second.next), { index: 3, total: 3 });
});

test('imageExceedsUploadLimit flags oversize long edge or file size', () => {
  assert.equal(imageExceedsUploadLimit({ width: 2048, height: 1024, fileSize: maxBytes }, config), false);
  assert.equal(imageExceedsUploadLimit({ width: 2049, height: 800, fileSize: 100 }, config), true);
  assert.equal(imageExceedsUploadLimit({ width: 800, height: 3000, fileSize: 100 }, config), true);
  assert.equal(imageExceedsUploadLimit({ width: 800, height: 600, fileSize: maxBytes + 1 }, config), true);
});

test('classifyImageUploads splits a mixed batch into ready and resize queues', () => {
  const items = [
    { name: 'ok.jpg', width: 1600, height: 900, fileSize: 2 * 1024 * 1024 },
    { name: 'wide.png', width: 4096, height: 2160, fileSize: 4 * 1024 * 1024 },
    { name: 'heavy.jpg', width: 1200, height: 800, fileSize: 12 * 1024 * 1024 },
    { name: 'edge.jpg', width: 2048, height: 2048, fileSize: maxBytes },
  ];

  const { ready, needsResize } = classifyImageUploads(items, config);

  assert.deepEqual(ready.map(item => item.name), ['ok.jpg', 'edge.jpg']);
  assert.deepEqual(needsResize.map(item => item.name), ['wide.png', 'heavy.jpg']);
});

test('getResizeDrawSource keeps full frame for long-edge and uses crop box otherwise', () => {
  const crop = { x: 8, y: 8, width: 84, height: 84 };
  assert.deepEqual(getResizeDrawSource('long-edge', crop, 4000, 3000), {
    sx: 0,
    sy: 0,
    sw: 4000,
    sh: 3000,
  });
  assert.deepEqual(getResizeDrawSource('3:2', crop, 4000, 3000), {
    sx: 320,
    sy: 240,
    sw: 3360,
    sh: 2520,
  });
});

test('group modal pipeline keeps valid photos and queues oversized ones for crop', () => {
  const inspected = [
    { name: 'ok.jpg', width: 1600, height: 900, fileSize: 800_000 },
    { name: 'big-1.png', width: 4096, height: 2304, fileSize: 3_000_000 },
    { name: 'big-2.jpg', width: 1200, height: 800, fileSize: 11 * 1024 * 1024 },
  ];
  const { ready, needsResize } = classifyImageUploads(inspected, config);
  const queue = enqueueResizeItems(emptyResizeQueue<typeof inspected[number]>(), needsResize);

  assert.deepEqual(ready.map(item => item.name), ['ok.jpg']);
  assert.deepEqual(queue.items.map(item => item.name), ['big-1.png', 'big-2.jpg']);
  assert.deepEqual(resizeQueueProgress(queue), { index: 1, total: 2 });
  assert.deepEqual(
    getResizeDrawSource('long-edge', { x: 8, y: 8, width: 84, height: 84 }, queue.items[0].width, queue.items[0].height),
    { sx: 0, sy: 0, sw: 4096, sh: 2304 },
  );

  const afterFirst = advanceResizeQueue(queue);
  assert.equal(afterFirst.items[0].name, 'big-2.jpg');
  assert.deepEqual(resizeQueueProgress(afterFirst), { index: 2, total: 2 });
});

test('resize queue advances one oversized file at a time', () => {
  const first = enqueueResizeItems(emptyResizeQueue<string>(), ['a.png', 'b.png']);
  assert.deepEqual(resizeQueueProgress(first), { index: 1, total: 2 });

  const afterMore = enqueueResizeItems(first, ['c.png']);
  assert.deepEqual(resizeQueueProgress(afterMore), { index: 1, total: 3 });
  assert.deepEqual(afterMore.items, ['a.png', 'b.png', 'c.png']);

  const second = advanceResizeQueue(afterMore);
  assert.deepEqual(resizeQueueProgress(second), { index: 2, total: 3 });

  const done = advanceResizeQueue(advanceResizeQueue(second));
  assert.deepEqual(done, { items: [], total: 0 });
  assert.equal(resizeQueueProgress(done), null);
});

test('aborting the resize queue drops remaining oversized files', () => {
  const queued = enqueueResizeItems(emptyResizeQueue<{ id: string }>(), [
    { id: 'one' },
    { id: 'two' },
    { id: 'three' },
  ]);
  const skipped = takeCurrentResizeItem(queued, 'one');
  assert.equal(skipped.next.items.length, 2);
  assert.deepEqual(emptyResizeQueue(), { items: [], total: 0 });
});

function gpsFile(little: boolean, badDenominator = false) {
  const bytes = new Uint8Array(140);
  bytes.set([255, 216, 255, 225, 0, 136, 69, 120, 105, 102, 0, 0]);
  const tiff = new DataView(bytes.buffer, 12);
  const short = (offset: number, value: number) => tiff.setUint16(offset, value, little);
  const long = (offset: number, value: number) => tiff.setUint32(offset, value, little);
  short(0, little ? 0x4949 : 0x4d4d); short(2, 42); long(4, 8);
  short(8, 1); short(10, 0x8825); short(12, 4); long(14, 1); long(18, 26);
  short(26, 4);
  for (let i = 0; i < 4; i++) {
    const pos = 28 + i * 12;
    short(pos, i + 1); short(pos + 2, i % 2 ? 5 : 2); long(pos + 4, i % 2 ? 3 : 2);
    if (i % 2) long(pos + 8, i === 1 ? 80 : 104);
    else tiff.setUint8(pos + 8, i === 0 ? 83 : 87);
  }
  [41, 30, 0, 28, 15, 0].forEach((n, i) => {
    long(80 + i * 8, n);
    long(84 + i * 8, badDenominator && i === 1 ? 0 : 1);
  });
  return new File([bytes], 'photo.jpg', {type:'image/jpeg'});
}

test('GPS reads both TIFF byte orders and hemisphere signs, rejects invalid or missing coordinates', async () => {
  for (const little of [true, false]) {
    assert.deepEqual((await readPhotoExifMetadata(gpsFile(little))).gps, {latitude: -41.5, longitude: -28.25});
    assert.equal((await readPhotoExifMetadata(gpsFile(little, true))).gps, undefined);
  }
  assert.equal((await readPhotoExifMetadata(new File(['no exif'], 'photo.png'))).gps, undefined);
});

test('GPS queries deduplicate identical coordinates regardless of group order', () => {
  const a = {latitude: 41, longitude: 28};
  const b = {latitude: 31, longitude: 121};
  assert.equal(gpsKey([a, b, b]), gpsKey([b, a]));
  assert.notEqual(gpsKey([a]), gpsKey([b]));
});

test('city matching uses bindings for identity and proximity only for suggestions', () => {
  const item: CityCandidate = {country: '土耳其', countryCode: 'TR', geonameId: 745044, geonameName: '伊斯坦堡',
    originalName: 'Istanbul', adminName: '伊斯坦布尔', latitude: '41.01384', longitude: '28.94966'};
  const old: GeoLocation = {country: '土耳其', city: '伊城', latitude: '41.01', longitude: '28.958', id: 'old', photoCount: 0, bindings: []};
  assert.equal(boundCity([old], item), undefined);
  assert.ok(possibleMatch(old, item));
  assert.ok(!possibleMatch({...old, country:'法国'}, item));
  old.bindings.push(item, {...item, geonameId: 99});
  assert.equal(boundCity([old], {...item, geonameId: 99})?.id, 'old');
  assert.ok(['伊城','istanbul','伊斯坦堡'].every(q => matches(old, q)));
});
