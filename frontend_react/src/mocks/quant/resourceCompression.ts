import type {ResourceCompressionResult} from '../../types/api/resources';
import {persistQuantState, quantState} from './state';

// A small valid WebP keeps the local-only preview and downloaded bytes consistent.
const sampleWebp = 'UklGRjoAAABXRUJQVlA4IC4AAADwAQCdASoCAAIAAIAOJZACdLoB+AAGQgAA/ccf+oM+QZ8gz9VL/5+Z3bi/nMAA';
const sampleSize = 66;

export function resolveQuantResourceCompression(request: Request): ResourceCompressionResult | Response | undefined {
    const match = new URL(request.url).pathname.match(/^\/api\/resource\/compress\/([^/]+)$/);
    if (!match || request.method !== 'POST') return undefined;
    const state = quantState();
    const asset = state.assets.find(row => row.id === decodeURIComponent(match[1]));
    if (!asset) return undefined;
    if (!request.headers.get('Authorization')) return Response.json({code: 403, msg: '请先登录'}, {status: 403});
    if (asset.compression) return {status: 'already_compressed', size: asset.size, compression: asset.compression};
    if (asset.type !== 'image' || !/\.(png|jpe?g)$/i.test(asset.name)) {
        return {status: 'skipped', reason: '仅支持尚未压缩的静态 PNG 或 JPEG'};
    }
    if (asset.size > 40 * 1024 * 1024) return {status: 'skipped', reason: '原图超过 40 MB'};
    if (asset.size <= sampleSize) return {status: 'skipped', reason: '图片格式不适用，或转换后体积未减少'};

    const compression = {originalSize: asset.size, mode: 'quality92' as const};
    asset.compression = compression;
    asset.name = `${asset.name.replace(/\.[^.]+$/, '').slice(0, 250) || 'image'}.webp`;
    asset.mimeType = 'image/webp';
    asset.size = sampleSize;
    asset.dataUrl = `data:image/webp;base64,${sampleWebp}`;
    for (const entry of state.entries) {
        for (const attachment of entry.attachments.filter(item => item.assetId === asset.id)) {
            Object.assign(attachment, {name: asset.name, fileExtension: '.webp', mimeType: asset.mimeType,
                fileSize: asset.size, url: asset.dataUrl});
        }
    }
    persistQuantState();
    return {status: 'compressed', size: asset.size, compression};
}
