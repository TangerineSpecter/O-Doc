import request from '../utils/request';
import type {CityCandidate, CityService, GeoLocation} from '../types/api/setting';

const path = '/settings/locations/';
export type Coordinates = {latitude: number; longitude: number};
export const getService = () => request.get<unknown, CityService>(path + 'service/');
export const saveService = (config: CityService) => request.put<unknown, CityService>(path + 'service/', config);
export const probeService = (username: string) => request.post<unknown, void>(path + 'probe/', {username});
export const lookup = (data: {query: string} | (Coordinates & {automatic?: boolean})) =>
    request.post<unknown, CityCandidate[]>(path + 'lookup/', data);
export const bindCity = (candidate: CityCandidate, targetId = '', city = '') =>
    request.post<unknown, GeoLocation>(path + 'bind/', {candidate, targetId, city});
export const mergeCities = (id: string, targetId: string) =>
    request.post<unknown, GeoLocation>(path + id + '/merge/', {targetId});
export const unbindCity = (id: string, geonameId: number) =>
    request.post<unknown, GeoLocation>(path + id + '/unbind/', {geonameId});
