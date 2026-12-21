import {useState} from 'react';
import {lookup} from '../../api/photoCities';
import type {CityCandidate, GeoLocation} from '../../types/api/setting';
import {boundCity, matches} from '../../utils/photoCities';
import {BindingForm, CityForm, credit, field, link, primary, row, title} from './CityForms';
import {message, type Library} from './useCityLibrary';

export function CandidateList({results, library, target, done}: {
    results: CityCandidate[]; library: Library; target?: GeoLocation; done: (city: GeoLocation) => void;
}) {
    const [chosen, setChosen] = useState<CityCandidate>();
    if (chosen && results.includes(chosen)) return <BindingForm admin={library.admin} candidate={chosen} cities={library.cities}
        target={target} done={done} cancel={() => setChosen(undefined)}/>;
    return <div className="max-h-56 overflow-y-auto scrollbar-hide">
        {results.map(candidate => {
            const known = boundCity(library.cities, candidate);
            return <button type="button" key={candidate.geonameId} className={row} disabled={!!known && !!target}
                onClick={() => known ? done(known) : setChosen(candidate)}>
                <span>{candidate.country} · {candidate.geonameName}
                    <small className="block text-slate-500">{candidate.originalName} · {candidate.adminName} · {candidate.geonameId}</small>
                </span>
                <span className="text-xs text-orange-600">{known ? '已录入 · ' + known.city : target ? '绑定' : '选择'}</span>
            </button>;
        })}
    </div>;
}

export function CitySearch({library, target, settings, done}: {
    library: Library; target?: GeoLocation; settings?: boolean; done: (city: GeoLocation) => void;
}) {
    const [manual, setManual] = useState(false);
    const [query, setQuery] = useState(target?.city || '');
    const [results, setResults] = useState<CityCandidate[]>();
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState('');
    const online = library.service?.enabled;
    const local = library.cities.filter(city => matches(city, query));
    const search = async (gps = false) => {
        if (busy || (!query.trim() && !gps)) return;
        setError(''); setResults(undefined); setBusy(true);
        try {
            setResults(await lookup(gps && target ? {latitude: Number(target.latitude), longitude: Number(target.longitude)} : {query: query.trim()}));
        } catch (e) { setError(message(e)); } finally { setBusy(false); }
    };
    const reset = () => {setManual(false); setQuery(''); setResults(undefined); setError('');};
    const finish = (city: GeoLocation) => { reset(); done(city); };
    return <div className="space-y-3 text-sm">
        {library.admin && !target && <div className="inline-flex rounded-full bg-slate-100 p-1">
            {[settings ? '在线搜索' : '在线查询', '手动录入'].map((label, index) =>
                <button key={label} type="button" className={'rounded-full px-3 py-1 text-xs ' +
                    (manual === Boolean(index) ? 'bg-white font-medium text-orange-600 shadow-sm' : 'text-slate-600')}
                    onClick={() => setManual(Boolean(index))}>{label}</button>)}
        </div>}
        {library.admin && manual ? <CityForm done={finish} cancel={reset}/> : <>
            {(!settings || online) && <div className="flex gap-2">
                <input placeholder={online ? '输入国家、城市或原名' : '搜索已有城市'} disabled={busy} value={query}
                    onChange={e => {setQuery(e.target.value); setResults(undefined); setError('');}} className={field}
                    onKeyDown={e => { if (e.key === 'Enter' && !e.nativeEvent.isComposing) {
                        e.preventDefault(); if (online) void search();
                    }}}/>
                {online && <button type="button" className={primary} disabled={busy || !query.trim()} onClick={() => search()}>{settings ? '查询城市' : '在线搜索'}</button>}
            </div>}
            {target && online && <button type="button" className={link} disabled={busy} onClick={() => search(true)}>按原坐标匹配</button>}
            {!settings && !target && <div className="max-h-40 overflow-y-auto scrollbar-hide">
                {local.map(city => <button key={city.id} type="button" className={row} onClick={() => finish(city)}>{title(city)}</button>)}
                {!local.length && <p className="text-xs text-slate-500">没有匹配的本地城市</p>}
            </div>}
            {busy && <p>查询中…</p>}
            {error && <p role="alert" className="text-red-600">{error}</p>}
            {results && (results.length ? <CandidateList library={library} results={results} target={target} done={finish}/> : <p>没有找到城市，请更换关键词</p>)}
            {online ? credit : <p className="text-xs text-slate-500">在线查询未启用，可手动录入地点。</p>}
        </>}
    </div>;
}
