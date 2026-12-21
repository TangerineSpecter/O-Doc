import {useState} from 'react';
import {MapPin} from 'lucide-react';
import type {GeoLocation} from '../../types/api/setting';
import {CityActions, type Action} from '../PhotoCities/CityActions';
import {CitySearch} from '../PhotoCities/CitySearch';
import {ServiceCard} from '../PhotoCities/ServiceCard';
import {link} from '../PhotoCities/CityForms';
import {useCityLibrary} from '../PhotoCities/useCityLibrary';
import {useToast} from '../common/ToastProvider';

const card = 'space-y-4 bg-white rounded-2xl border border-slate-200 p-6 shadow-sm';

export const LocationSettings = () => {
    const library = useCityLibrary();
    const {admin, cities, service, loading, error} = library;
    const [action, show] = useState<Action>();
    const toast = useToast();
    const groups = new Map<string, GeoLocation[]>();
    for (const city of cities) {
        if (!groups.has(city.country)) groups.set(city.country, []);
        groups.get(city.country)?.push(city);
    }
    if (loading) return <div className={card}>正在加载地点库…</div>;
    return <div className="space-y-6 text-slate-800">
        {error && <div className={card}>{error} <button className={link} onClick={library.retry}>重试</button></div>}
        {admin && service && <ServiceCard initial={service} done={library.setService}/>}
        <section className={card}>
            <h3 className="flex items-center gap-2 font-bold"><MapPin size={18} className="text-orange-500"/>拍摄地点库</h3>
            {admin && <p className="text-sm text-slate-500">所有账号共用此地点库。修改名称、坐标或归并城市会更新所有关联照片的地点。</p>}
            {admin ? <CitySearch settings library={library} done={city => {
                library.remember(city); toast.success('已录入 ' + city.city);
            }}/> : <p className="text-sm text-slate-500">所有账号共用此地点库。管理员统一维护名称、坐标和绑定。上传时可选择已有城市{service?.enabled ? '或在线添加标准城市' : ''}。</p>}
        </section>
        <section className={card}>
            <header className="flex flex-wrap items-center justify-between gap-2">
                <div><h3 className="font-bold">已录入地点</h3>
                    <p className="mt-1 text-sm text-slate-500">{cities.length} 个城市，{groups.size} 个国家</p></div>
                {admin && service?.enabled && cities.some(city => !city.bindings.length) &&
                    <button className={link} onClick={() => show({kind: '批量匹配'})}>批量匹配 GeoNames</button>}
            </header>
            {!cities.length && !error && <p className="text-sm text-slate-500">暂无地点，可在上传照片时添加。</p>}
            {[...groups.entries()].map(([country, items]) => <div key={country}>
                <h4 className="mb-2 flex items-center gap-2 font-semibold"><MapPin size={16} className="text-emerald-500"/>{country}</h4>
                <div className="divide-y divide-slate-100 rounded-xl border border-slate-100 bg-slate-50">
                    {items.map(city => <div key={city.id} className="flex flex-wrap items-center justify-between gap-3 p-4">
                        <div className="min-w-0 space-y-1 break-words">
                            <strong>{city.city}</strong>
                            <span className="ml-2 text-xs text-slate-500">{city.bindings.length ? '已绑定 ' + city.bindings.length + ' 项' : '未绑定'}{admin && ` · ${city.photoCount} 张照片`}</span>
                            {city.bindings.map(b => <p key={b.geonameId} className="text-xs text-slate-600">{b.geonameName} · {b.originalName} · ID {b.geonameId}</p>)}
                            <p className="text-xs text-slate-500">{city.latitude}, {city.longitude}</p>
                        </div>
                        {admin && <div className="flex flex-wrap gap-4 text-sm">
                            {(['编辑', '绑定管理', '归并', '删除'] as const).map(kind =>
                                <button key={kind} className={kind === '删除' ? 'text-red-500' : 'text-slate-600 hover:text-orange-600'}
                                    onClick={() => show({kind, city})}>{kind}</button>)}
                        </div>}
                    </div>)}
                </div>
            </div>)}
        </section>
        {admin && action && <CityActions library={library} action={action} close={() => show(undefined)}/>}
    </div>;
};
