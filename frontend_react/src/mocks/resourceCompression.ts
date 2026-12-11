import type {ResourceCompressionResult, ResourceItem} from '../types/api/resources';
import {diaryLibraryImage} from './diaryLibrary';

const makeImage = (id: string, name: string, size: number): ResourceItem => ({
    id, name, size, type: 'image', date: '2026-12-08 09:35', linked: false,
    fileExists: true, sourceArticle: null, canCompress: true,
});
const images: ResourceItem[] = [
    makeImage('local-compression-river', '河畔旅行.png', 2159439),
    makeImage('local-compression-chongqing', '重庆夜景.png', 3378228),
    {...makeImage('local-gallery-photo', '图片文集照片.png', 4600000), linked: true,
        sourceType: 'image', sourceImage: {id: 'local-photo', title: '图片文集照片', collId: 'local-gallery'}},
    {
        ...makeImage('local-compression-processed', '旅行作品.webp', 223566), canCompress: false,
        compression: {originalSize: 2159439, mode: 'quality92'},
    },
];

export function resourceCompressionItems(empty: boolean): ResourceItem[] {
    return empty ? [] : images;
}

export async function resolveResourceCompression(request: Request, empty: boolean): Promise<unknown> {
    const path = new URL(request.url).pathname;
    const match = path.match(/^\/api\/resource\/(compress|download|view)\/([^/]+)$/);
    if (!match) return undefined;
    const row = !empty && images.find(image => image.id === match[2]);
    if (match[1] === 'compress' && request.method === 'POST') {
        if (!request.headers.get('Authorization')) return Response.json({code: 403, msg: '请先登录'}, {status: 403});
        if (!row) return Response.json({code: 404, msg: '图片不存在'}, {status: 404});
        if (row.compression) return {status: 'already_compressed', size: row.size, compression: row.compression} satisfies ResourceCompressionResult;
        row.compression = {originalSize: row.size, mode: 'quality92'};
        row.size = row.id.endsWith('river') ? 223566 : 371108;
        row.name = row.name.replace(/\.png$/, '.webp');
        row.canCompress = false;
        return {status: 'compressed', size: row.size, compression: row.compression} satisfies ResourceCompressionResult;
    }
    if (row && request.method === 'GET') return new Response(diaryLibraryImage, {headers: {'Content-Type': 'image/svg+xml'}});
    return undefined;
}
