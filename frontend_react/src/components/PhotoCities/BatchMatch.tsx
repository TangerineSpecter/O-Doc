import {useEffect, useState} from 'react';
import {bindCity, lookup} from '../../api/photoCities';
import type {CityCandidate, GeoLocation} from '../../types/api/setting';
import {boundCity} from '../../utils/photoCities';
import {primary, title} from './CityForms';
import {message, type Library} from './useCityLibrary';

type Pair = {city: GeoLocation; candidate?: CityCandidate; error?: string};

export function BatchMatch({library, close}: {library: Library; close: () => void}) {
    const [original] = useState(library.cities);
    const [rows, setRows] = useState<Pair[]>([]);
    const [selected, setSelected] = useState<string[]>([]);
    const [busy, setBusy] = useState(true);
    const [error, setError] = useState('');
    useEffect(() => {
        let live = true;
        const run = async () => {
            for (const city of original.filter(item => !item.bindings.length)) {
                if (!live) break;
                let pair: Pair;
                try {
                    const [candidate] = await lookup({latitude: Number(city.latitude), longitude: Number(city.longitude)});
                    const known = candidate && boundCity(original, candidate);
                    pair = {city, candidate, error: known ? '已绑定 ' + title(known) : undefined};
                } catch (e) {pair = {city, error: message(e)};}
                if (live) setRows(old => [...old, pair]);
            }
            if (live) setBusy(false);
        };
        const timer = window.setTimeout(run, 50);
        return () => {live = false; window.clearTimeout(timer);};
    }, [original]);
    const submit = async () => {
        setBusy(true);
        try {
            for (const {city, candidate} of rows) {
                if (candidate && selected.includes(city.id)) {
                    library.remember(await bindCity(candidate, city.id));
                    setSelected(old => old.filter(id => id !== city.id));
                }
            }
            close();
        } catch (e) {setError(message(e));} finally {setBusy(false);}
    };
    return <div className="space-y-3 text-sm">
        <p>按原坐标查询附近城市。请核对名称和行政区，勾选正确的结果。</p>
        {rows.map(({city, candidate, error}) => <label key={city.id} className="flex gap-3 rounded-lg bg-slate-50 p-3">
            <input type="checkbox" className="accent-orange-500" checked={selected.includes(city.id)}
                disabled={busy || !candidate || !!error || !!boundCity(library.cities, candidate) ||
                    rows.some(r => r.candidate?.geonameId === candidate.geonameId && r.city.id !== city.id && selected.includes(r.city.id))}
                onChange={e => setSelected(e.target.checked ? [...selected, city.id] : selected.filter(id => id !== city.id))}/>
            <span>{title(city)} → {error || (candidate ?
                [candidate.country, candidate.adminName, candidate.geonameName, candidate.originalName, candidate.geonameId].filter(Boolean).join(' · ') : '未匹配')}</span>
        </label>)}
        {error && <p role="alert">{error}</p>}
        <button className={primary} disabled={busy || !selected.length} onClick={submit}>{busy ? '处理中…' : '确认绑定 ' + selected.length + ' 项'}</button>
    </div>;
}
