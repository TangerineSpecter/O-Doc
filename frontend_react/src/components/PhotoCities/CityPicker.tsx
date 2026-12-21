import {useEffect, useState} from 'react';
import type {Coordinates} from '../../api/photoCities';
import type {GeoLocation} from '../../types/api/setting';
import {gpsKey} from '../../utils/photoCities';
import {Select} from '../common/Select';
import {useCityLibrary} from './useCityLibrary';
import {useGpsCities} from './useGpsCities';
import {CitySearch, CandidateList} from './CitySearch';
import {link, credit} from './CityForms';

interface Props {
    points: Coordinates[];
    preserve: boolean;
    country: string;
    city: string;
    value: string;
    onChange: (location?: GeoLocation, countryOnly?: string) => void;
    onPending: (pending: boolean) => void;
}

export function CityPicker({points, preserve, value, country, city, onChange, onPending}: Props) {
    const library = useCityLibrary();
    const [open, setOpen] = useState(false);
    const [manual, setManual] = useState(preserve);
    const {status, options, pending} = useGpsCities(gpsKey(points), library, manual, onChange);
    useEffect(() => {
        onPending(pending || options.length > 0);
        return () => onPending(false);
    }, [pending, options.length, onPending]);
    const choose = (location?: GeoLocation, countryOnly = '') => {
        setManual(true);
        setOpen(false);
        if (location) library.remember(location);
        onChange(location, countryOnly);
    };
    const countries = [...new Set([country, ...library.cities.map(item => item.country)].filter(Boolean))]
        .sort((a, b) => a.localeCompare(b, 'zh-CN'));
    const cities = library.cities.filter(item => item.country === country)
        .sort((a, b) => a.city.localeCompare(b.city, 'zh-CN'));
    const canSearch = library.admin || library.service?.enabled;
    return <div className="space-y-1.5 text-sm text-slate-700">
        <div className="flex min-h-5 items-center justify-between gap-2">
            <span className="font-semibold">拍摄地点</span>
            <div className="flex gap-3">
                {(value || country || city) && <button type="button" className={link} onClick={() => choose()}>清除</button>}
                {canSearch && <button type="button" className={link} aria-expanded={open} onClick={() => setOpen(!open)}>
                    {open ? '收起' : '搜索城市'}
                </button>}
            </div>
        </div>
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <Select menuPortal={true} ariaLabel="拍摄国家" value={country}
                options={countries.map(name => ({value: name, label: name}))}
                placeholder={library.loading ? '加载地点…' : '选择国家'} emptyMessage="暂无已录入的国家"
                onChange={name => { if (name !== country) choose(undefined, name); else setManual(true); }}/>
            <Select menuPortal={true} ariaLabel="拍摄城市" value={value}
                options={cities.map(item => ({value: item.id, label: item.city}))}
                placeholder={city || '选择城市'} emptyMessage={country ? '该国家暂无城市' : '请先选择国家'}
                onChange={id => choose(cities.find(item => item.id === id), country)}/>
        </div>
        {library.error && <button type="button" className={link} onClick={library.retry}>{library.error}，重试</button>}
        {status && <div role="status" className="text-xs text-slate-500">{status} {credit}</div>}
        {(pending || !!options.length) && <button type="button" className={link} onClick={() => choose()}>跳过定位</button>}
        {!!options.length && <CandidateList results={options} library={library} done={choose}/>}
        {open && <div className="rounded-xl border border-slate-200 bg-white p-3">
            <CitySearch library={library} done={choose}/>
        </div>}
    </div>;
}
