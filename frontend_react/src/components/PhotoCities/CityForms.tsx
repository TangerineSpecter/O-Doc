import {useState} from 'react';
import {Select} from '../common/Select';
import {saveGeoLocation} from '../../api/setting';
import {bindCity} from '../../api/photoCities';
import type {GeoLocation, CityCandidate} from '../../types/api/setting';
import {possibleMatch} from '../../utils/photoCities';
import {message} from './useCityLibrary';

export const field = 'w-full min-w-0 rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-sm outline-none focus:border-orange-400 focus:ring-2 focus:ring-orange-100';
export const primary = 'shrink-0 rounded-lg bg-orange-500 px-4 py-2 text-sm font-medium text-white hover:bg-orange-600 disabled:opacity-50';
export const link = 'shrink-0 text-sm font-medium text-orange-600 hover:text-orange-700 disabled:opacity-40';
export const row = 'flex w-full items-center justify-between gap-2 rounded-lg px-3 py-2 text-left text-sm hover:bg-orange-50';
export const title = (item: GeoLocation) => item.country + ' · ' + item.city;
export const credit = <a className="text-xs text-slate-500 underline" href="https://www.geonames.org/" target="_blank" rel="noreferrer">地名数据 © GeoNames</a>;

interface ResultProps {
    done: (city: GeoLocation) => void;
    cancel: () => void;
}

function SaveActions({save, done, cancel, label}: ResultProps & {save: () => Promise<GeoLocation>; label: string}) {
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState('');
    const submit = async () => {
        setBusy(true);
        try { done(await save()); } catch (e) { setError(message(e)); }
        finally { setBusy(false); }
    };
    return <>
        {error && <p role="alert" className="text-xs text-red-600">{error}</p>}
        <div className="flex items-center justify-end gap-4">
            <button type="button" disabled={busy} onClick={cancel}>取消</button>
            <button type="button" disabled={busy} onClick={submit} className={primary}>{busy ? '保存中…' : label}</button>
        </div>
    </>;
}

export function CityForm({initial, ...props}: ResultProps & {initial?: GeoLocation}) {
    const [draft, update] = useState({country: initial?.country || '', city: initial?.city || '',
        latitude: initial?.latitude || '', longitude: initial?.longitude || ''});
    const save = async () => {
        if (Object.values(draft).some(x => !x.trim())) throw new Error('请填写国家、城市、纬度和经度');
        const latitude = Number(draft.latitude), longitude = Number(draft.longitude);
        if (!(Math.abs(latitude) <= 90 && Math.abs(longitude) <= 180)) throw new Error('请检查经纬度范围');
        return saveGeoLocation({...draft, id: initial?.id, latitude: latitude.toFixed(6), longitude: longitude.toFixed(6)});
    };
    return <div className="space-y-3 text-sm">
        <div className="grid grid-cols-2 gap-2">
            {(['country','city','latitude','longitude'] as const).map((key, i) =>
                <label key={key} className="space-y-1 text-xs text-slate-600">{['国家','城市显示名','纬度','经度'][i]}
                    <input className={field} maxLength={100} value={draft[key]} onChange={e => update({...draft, [key]: e.target.value})}/>
                </label>)}
        </div>
        <SaveActions {...props} save={save} label={initial ? '保存修改' : '添加地点'}/>
    </div>;
}

export function BindingForm({admin, candidate, cities, target, ...props}: ResultProps & {
    admin: boolean; candidate: CityCandidate; cities: GeoLocation[]; target?: GeoLocation;
}) {
    const [name, setName] = useState(candidate.geonameName);
    const similar = cities.filter(city => possibleMatch(city, candidate));
    const [id, choose] = useState(target?.id || (similar.length === 1 ? similar[0].id : ''));
    const options = cities.filter(city => city.country === candidate.country ||
        city.bindings.some(item => item.countryCode === candidate.countryCode));
    return <div className="space-y-3 rounded-xl bg-slate-50 p-3 text-sm text-slate-700">
        <strong>{candidate.country} · {candidate.geonameName} {candidate.originalName}</strong>
        <p className="text-xs text-slate-500">{candidate.adminName} · {candidate.latitude}, {candidate.longitude} · ID {candidate.geonameId}</p>
        {admin ? <>
            {target ? <p>绑定到 {title(target)}，保留原名称和坐标</p> :
                <Select value={id} menuPortal={true} ariaLabel="关联已有城市或新增" onChange={choose}
                    options={[{value: '', label: '新增城市'}, ...options.map(city => ({value: city.id,
                        label: '关联 ' + title(city) + (similar.includes(city) ? '（可能匹配）' : '')}))]}/>}
            {!id && <label className="block">城市显示名<input className={field} maxLength={100} value={name} onChange={e => setName(e.target.value)}/></label>}
            <SaveActions {...props} label={id ? '确认绑定' : '添加地点'} save={() => bindCity(candidate, id, name.trim())}/>
        </> : <>
            {similar.map(city => <button type="button" className={row} key={city.id}
                onClick={() => props.done(city)}>使用已有地点 · {title(city)}</button>)}
            {similar.some(city => city.country === candidate.country && city.city === candidate.geonameName)
                ? <button type="button" className={link} onClick={props.cancel}>返回</button>
                : <SaveActions {...props} label="添加标准城市" save={() => bindCity(candidate)}/>}
        </>}
    </div>;
}
