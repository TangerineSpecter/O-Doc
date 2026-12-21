import {useState} from 'react';
import {createPortal} from 'react-dom';
import {X} from 'lucide-react';
import {useEscapeDismissal} from '../../hooks/useEscapeDismissal';
import {deleteGeoLocation} from '../../api/setting';
import {mergeCities, unbindCity} from '../../api/photoCities';
import type {GeoLocation} from '../../types/api/setting';
import {Select} from '../common/Select';
import {BatchMatch} from './BatchMatch';
import {CityForm, link, primary, title} from './CityForms';
import {message, type Library} from './useCityLibrary';
import {CitySearch} from './CitySearch';

export type Action = {kind: '批量匹配'} | {kind: '编辑' | '绑定管理' | '归并' | '删除'; city: GeoLocation};

export function CityActions({action, library, close}: {action: Action; library: Library; close: () => void}) {
    const [target, setTarget] = useState('');
    const [error, setError] = useState('');
    const [busy, setBusy] = useState(false);
    useEscapeDismissal(!busy, close);
    const city = 'city' in action ? action.city : undefined;
    const done = (item: GeoLocation) => { library.remember(item); close(); };
    const run = async (gid?: number) => {
        if (!city) return;
        setBusy(true);
        try {
            if (gid) library.remember(await unbindCity(city.id, gid));
            else if (action.kind === '归并') library.remember(await mergeCities(city.id, target), city.id);
            else {
                await deleteGeoLocation(city.id);
                library.setCities(old => old.filter(item => item.id !== city.id));
            }
            close();
        } catch (e) {setError(message(e));} finally { setBusy(false); }
    };
    return createPortal(<div className="fixed inset-0 z-[110] flex items-center justify-center bg-slate-900/40 p-4">
        <section role="dialog" aria-modal="true" aria-label={action.kind}
            className="max-h-[85vh] w-full max-w-xl space-y-4 overflow-y-auto scrollbar-hide rounded-2xl bg-white p-6 text-sm shadow-xl">
            <header className="flex items-center justify-between">
                <h3 className="font-bold">{action.kind} {city && title(city)}</h3>
                <button disabled={busy} onClick={close} aria-label="关闭"><X size={18}/></button>
            </header>
            {city && action.kind === '编辑' && <CityForm initial={city} done={done} cancel={close}/>}
            {city && action.kind === '绑定管理' && <>
                {city.bindings.map(b => <div key={b.geonameId} className="flex justify-between gap-2">
                    {b.geonameName} · {b.originalName} · {b.geonameId}
                    <button className={link} disabled={busy} onClick={() => run(b.geonameId)}>解除绑定</button>
                </div>)}
                <CitySearch settings target={city} library={library} done={done}/>
            </>}
            {city && action.kind === '归并' && <>
                <p>将此城市的 {city.photoCount} 张照片和全部绑定迁到目标城市，保留目标名称和坐标，删除原地点。</p>
                <Select menuPortal={true} ariaLabel="目标城市" value={target} onChange={setTarget} placeholder="选择目标城市"
                    options={library.cities.filter(item => item.id !== city.id && item.country === city.country)
                        .map(item => ({value: item.id, label: title(item)}))}/>
                <button className={primary} disabled={busy || !target} onClick={() => run()}>确认归并</button>
            </>}
            {city && action.kind === '删除' && (city.photoCount ? <p>仍有照片关联，请先归并到其他城市或更换照片地点。</p> :
                <button className={primary} disabled={busy} onClick={() => run()}>确认删除地点和绑定</button>)}
            {action.kind === '批量匹配' && <BatchMatch library={library} close={close}/>}
            {error && <p role="alert" className="text-red-600">{error}</p>}
        </section>
    </div>, document.body);
}
