import type {CityCandidate, CityService, GeoLocation, SaveGeoLocationParams} from '../../types/api/setting';
import type {Image} from '../../api/image';
import {boundCity} from '../../utils/photoCities';

const samples: CityCandidate[] = [
    {country: '中国', countryCode: 'CN', geonameId: 1796236, geonameName: '上海', originalName: 'Shanghai', adminName: '上海', latitude: '31.230400', longitude: '121.473700'},
    {country: '土耳其', countryCode: 'TR', geonameId: 745044, geonameName: '伊斯坦堡', originalName: 'Istanbul', adminName: '伊斯坦布尔', latitude: '41.013840', longitude: '28.949660'},
    {country: '日本', countryCode: 'JP', geonameId: 1853909, geonameName: '大阪', originalName: 'Osaka', adminName: '大阪府', latitude: '34.693700', longitude: '135.502300'},
    {country: '中国', countryCode: 'CN', geonameId: 1809858, geonameName: '广州', originalName: 'Guangzhou', adminName: '广东', latitude: '23.129100', longitude: '113.264400'},
];
const initial = (): GeoLocation[] => [{id: 'local-shanghai', country: '中国', city: '上海', latitude: '31.230400', longitude: '121.473700', photoCount: 0, bindings: []}];
const defaults: CityService = {username: 'local-demo', enabled: true, autoGps: true};
let config = defaults;
let cities = initial();
let seq = 0;
export const cityById = (id: unknown) => cities.find(city => city.id === id) || null;
export function resetCities() {cities = initial(); config = defaults; seq = 0;}
const fail = (msg: string) => Response.json({code: 400, msg, data: null}, {status: 400});

export async function cityRoute(request: Request, empty: boolean, photos: Image[], member = false) {
    const route = new URL(request.url).pathname.slice('/api/settings/locations/'.length).split('/');
    const forbidden = () => Response.json({code: 403, msg: '仅管理员可维护全局地点', data: null}, {status: 403});
    if (member && request.method !== 'GET' && !['lookup', 'bind'].includes(route[0])) return forbidden();
    const visible = (city: GeoLocation) => member ? {...city, photoCount: 0} : city;
    for (const city of cities) city.photoCount = photos.filter(p => p.location === city.id).length;
    const current = cityById(route[0]);
    if (request.method === 'GET') {
        if (route[0] === 'service') return member ? {...config, username: ''} : config;
        if (route[0]) return current ? visible(current) : fail('无此地点');
        return empty ? [] : cities.map(visible);
    }
    if (request.method === 'DELETE') {
        if (!current || current.photoCount) return fail('无法删除');
        cities = cities.filter(city => city !== current);
        return null;
    }
    const body = await request.json();
    if (route[0] === 'service') {config = body; return config;}
    if (route[0] === 'probe') return body.username ? null : fail('缺少用户名');
    if (route[0] === 'lookup') {
        if (empty) return [];
        if (!config.enabled) return fail('未开启查询');
        const results = member ? samples.map(item => ({...item, proof: 'mock-' + item.geonameId})) : samples;
        if (body.query) return results.filter(item => Object.values(item).join(' ').toLowerCase().includes(body.query.toLowerCase()));
        const distance = (item: CityCandidate) => Math.hypot(Number(item.latitude) - body.latitude, Number(item.longitude) - body.longitude);
        return results.filter(item => distance(item) < 2).sort((a, b) => distance(a) - distance(b)).slice(0, 1);
    }
    function updatePhotos(source: GeoLocation, target: GeoLocation) {
        for (const image of photos.filter(p => p.location === source.id)) Object.assign(image, {
            location: target.id, locationDetail: target, country: target.country, city: target.city,
            latitude: target.latitude, longitude: target.longitude,
        });
    }
    const target = cityById(body.targetId);
    if (route[0] === 'bind') {
        const candidate: CityCandidate = body.candidate;
        if (member && (body.targetId || body.city || !config.enabled || !samples.some(item =>
            candidate.proof === 'mock-' + item.geonameId &&
            Object.entries(item).every(([key, value]) => candidate[key as keyof CityCandidate] === value)))) return forbidden();
        if (target && target.country !== candidate.country && !target.bindings.some(b => b.countryCode === candidate.countryCode)) return fail('国家不一致');
        const known = boundCity(cities, candidate);
        if (known) return target && target !== known ? fail('已绑定其他地点') : visible(known);
        const {country, latitude, longitude, proof: _proof, ...binding} = candidate;
        const city = body.city || binding.geonameName;
        if (!target && cities.some(c => c.country === country && c.city === city)) return fail('地点重复');
        const item = target || {id: 'geo-' + ++seq, country, city, latitude, longitude, bindings: [], photoCount: 0} as GeoLocation;
        item.bindings.push(binding);
        if (!target) cities.push(item);
        return visible(item);
    }
    if (current && route[1] === 'merge' && target && target !== current) {
        updatePhotos(current, target);
        target.bindings.push(...current.bindings);
        target.photoCount += current.photoCount;
        cities = cities.filter(c => c !== current);
        return target;
    }
    if (current && route[1] === 'unbind') {
        current.bindings = current.bindings.filter(item => item.geonameId !== body.geonameId);
        return current;
    }
    if (route[1] || (!current && route[0])) return fail('无此操作');
    const {country, city, latitude, longitude}: SaveGeoLocationParams = body;
    if (cities.some(c => c !== current && c.city === city && c.country === country)) return fail('地点重复');
    const item = current || {id: 'manual-' + ++seq, bindings: [], photoCount: 0, country, city, latitude, longitude};
    Object.assign(item, {country, city, latitude, longitude});
    if (!current) cities.push(item);
    else updatePhotos(current, item);
    return item;
}
