import {useAuth} from '../../contexts/AuthContext';
import {useEffect, useState} from 'react';
import {getGeoLocations} from '../../api/setting';
import {getService} from '../../api/photoCities';
import type {GeoLocation, CityService} from '../../types/api/setting';

export const message = (error: unknown) => error instanceof Error ? error.message : '地点服务不可用';

export function useCityLibrary() {
    const admin = Boolean(useAuth().userInfo?.isSuperuser);
    const [cities, setCities] = useState<GeoLocation[]>([]);
    const [service, setService] = useState<CityService>();
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState('');
    const [version, reload] = useState(0);
    useEffect(() => {
        let live = true;
        Promise.allSettled([getGeoLocations(), getService()]).then(([list, config]) => {
            if (!live) return;
            if (list.status === 'fulfilled') setCities(list.value);
            if (config.status === 'fulfilled') setService(config.value);
            if (list.status === 'rejected' || config.status === 'rejected') setError('地点或服务配置加载失败');
            setLoading(false);
        });
        return () => { live = false; };
    }, [version]);
    const remember = (city: GeoLocation, remove?: string) => setCities(old =>
        [...old.filter(item => item.id !== city.id && item.id !== remove), city]
            .sort((a, b) => a.country.localeCompare(b.country) || a.city.localeCompare(b.city)));
    return {admin, cities, service, setService, setCities, remember, error, loading, retry: () => { setLoading(true); setError(''); reload(n => n + 1); }};
}

export type Library = ReturnType<typeof useCityLibrary>;
