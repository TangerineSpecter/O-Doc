import {resolveResourceCompression} from './resourceCompression';
import {resolveQuantResourceCompression} from './quant/resourceCompression';
import {resolveCreatedArticle} from './createdArticles';
import {resolveVideoNote} from './videoNotes';
import {resolveVideoASR} from './videoAsr';
import {resolveMemoRoute} from './memos';
import {resolvePerformanceRoute} from './performance';
import {localStatistics, localReadDuration} from './statistics';
import type {PendingArticleIllustration} from '../types/api/prompt';
import {resolveDiaryRoute} from './diary';
import {delay, http, HttpResponse} from 'msw';
import {resolveLocalRoute} from './agentWorld/routes';
import {resolveQuantRoute} from './quant/routes';
import {resolveImageGalleryRoute} from './imageGallery/groupRoutes';
import {resolveNovelReaderRoute} from './novel/readerRoutes';
import {analyticsTiming} from './agentWorld/analyticsTiming';
import {resolveModelSettingsRoute} from './modelSettings';
import packageJson from '../../package.json' with {type: 'json'};

export const localHandlers = [
    http.get('/api/prompt/article-illustration/pending', () => HttpResponse.json({code: 200, msg: '本地样例', data: [] satisfies PendingArticleIllustration[]})),
    http.get('https://api.github.com/repos/TangerineSpecter/O-Doc/tags', () => HttpResponse.json([{name: `v${packageJson.version}`, commit: {sha: '0'.repeat(40)}}])),
    http.all('/api/*', async ({request}) => {
        const params = new URLSearchParams(location.search);
        const state = params.get('mockState');
        const member = params.get('mockRole') === 'member';
        if (member && request.method === 'GET' && new URL(request.url).pathname === '/api/user/profile') {
            return HttpResponse.json({code: 200, msg: '本地样例', data: {
                userid: 'local-user', username: 'local', nickname: '普通用户', email: 'local@example.com',
                avatar: '/favicon.svg', isStaff: false, isSuperuser: false, isAdmin: false, role: 'user',
            }});
        }
        const archivedDetail = new URL(request.url).pathname === '/api/settings/agent-world/combat/explorations/local-exploration/';
        if (state === 'archived-slow' && archivedDetail) await delay(1800);
        if (state === 'archived-error' && archivedDetail) {
            return HttpResponse.json({code: 503, msg: '本地模拟探索记录加载失败', data: null}, {status: 503});
        }
        if (state === 'slow') await delay(new URL(request.url).pathname === '/api/maintenance/overview' ? 3600 : 1800);
        const url = new URL(request.url);
        if ((url.pathname === '/api/stats/dashboard' && request.method === 'GET') ||
            (url.pathname === '/api/stats/report/duration' && request.method === 'POST')) {
            if (state === 'error') return HttpResponse.json({code: 503, msg: '本地统计服务暂不可用', data: null}, {status: 503});
            if (request.method === 'POST') return localReadDuration(request);
            return HttpResponse.json({code: 200, msg: '成功', data: localStatistics(url, state === 'empty')});
        }
        if (state === 'error' && (new URL(request.url).pathname === '/api/settings/agent-relations/' || new URL(request.url).pathname.startsWith('/api/message/notifications/') || new URL(request.url).pathname === '/api/settings/config/get_memos_push_config/' || new URL(request.url).pathname.startsWith('/api/settings/providers/') || new URL(request.url).pathname.startsWith('/api/settings/models/') || new URL(request.url).pathname.startsWith('/api/diary/') || new URL(request.url).pathname.startsWith('/api/memo/') || (new URL(request.url).pathname.startsWith('/api/resource/') && new URL(request.url).pathname !== '/api/resource/list') || new URL(request.url).pathname.startsWith('/api/settings/agent-world/') || new URL(request.url).pathname.startsWith('/api/quant/') || new URL(request.url).pathname.startsWith('/api/anthology/') || new URL(request.url).pathname.startsWith('/api/novel/') || new URL(request.url).pathname.startsWith('/api/article/image/') || url.pathname.startsWith('/api/settings/locations/') || new URL(request.url).pathname === '/api/article/list')) {
            return HttpResponse.json({code: 503, msg: '本地模拟接口失败，可切回样例状态重试', data: null}, {status: 503});
        }
        if (url.pathname.startsWith('/api/resource/compress/')) {
            if (state === 'compression-slow') await delay(1600);
            if (state === 'compression-error') return HttpResponse.json(
                {code: 503, msg: '本地模拟压缩失败，可切回样例状态重试', data: null}, {status: 503},
            );
        }
        const compressed = resolveQuantResourceCompression(request) ?? await resolveResourceCompression(request, state === 'empty');
        if (compressed instanceof Response) return compressed;
        if (compressed !== undefined) return HttpResponse.json({code: 200, msg: '本地样例', data: compressed});
        const createdArticle = await resolveCreatedArticle(request.clone());
        if (createdArticle instanceof Response) return createdArticle;
        if (createdArticle !== undefined) return HttpResponse.json({code: 200, msg: '本地样例', data: createdArticle});
        const asrData = await resolveVideoASR(request.clone(), state);
        if (asrData instanceof Response) return asrData;
        if (asrData !== undefined) return HttpResponse.json({code: 200, msg: '本地样例', data: asrData});
        const videoData = await resolveVideoNote(request.clone(), state);
        if (videoData instanceof Response) return videoData;
        if (videoData !== undefined) return HttpResponse.json({code: 200, msg: '本地样例', data: videoData});
        const performanceData = await resolvePerformanceRoute(request.clone(), state);
        if (performanceData instanceof Response) return performanceData;
        if (performanceData !== undefined) return HttpResponse.json({code: 200, msg: '本地样例', data: performanceData});
        const modelData = await resolveModelSettingsRoute(request.clone(), state === 'empty');
        if (modelData instanceof Response) return modelData;
        if (modelData !== undefined) return HttpResponse.json({code: 200, msg: '本地样例', data: modelData});
        const memoData = await resolveMemoRoute(request.clone(), state === 'empty');
        if (memoData instanceof Response) return memoData;
        if (memoData !== undefined) return HttpResponse.json({code: 200, msg: '本地样例', data: memoData});
        const diaryData = await resolveDiaryRoute(request.clone(), state === 'empty');
        if (diaryData instanceof Response) return diaryData;
        if (diaryData !== undefined) return HttpResponse.json({code: 200, msg: '本地样例', data: diaryData});
        const quantData = url.pathname.startsWith('/api/anthology/detail/local-photo-')
            ? undefined : await resolveQuantRoute(request.clone());
        const imageData = quantData === undefined ? await resolveImageGalleryRoute(request.clone(), state === 'empty', member) : undefined;
        const novelData = quantData === undefined && imageData === undefined ? await resolveNovelReaderRoute(request.clone(), state === 'empty') : undefined;
        const data = quantData !== undefined ? quantData : imageData !== undefined ? imageData : novelData !== undefined ? novelData : await resolveLocalRoute(request);
        if (data instanceof Response) return data;
        if (data === undefined) return;
        if (['/api/settings/agent-world/token-usage/export/', '/api/settings/agent-world/token-usage/observation-export/'].includes(new URL(request.url).pathname)) {
            return HttpResponse.json(data, {headers: {'Content-Disposition': 'attachment; filename="local-token-report.json"', 'Cache-Control': 'no-store'}});
        }
        if (new URL(request.url).pathname === '/api/settings/agent-world/analytics/') {
            return HttpResponse.json({code: 200, msg: '本地样例', data}, {headers: {'Server-Timing': analyticsTiming}});
        }
        return HttpResponse.json({code: 200, msg: '本地样例', data});
    }),
];

// Fail closed: a missing mock must never reach a running real backend.
export const unhandledLocalApi = http.all('/api/*', ({request}) => HttpResponse.json({
    code: 501, msg: `尚未提供本地样例: ${request.method} ${new URL(request.url).pathname}`, data: null,
}, {status: 501}));
