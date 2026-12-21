import {useState} from 'react';
import {Globe2} from 'lucide-react';
import {probeService, saveService} from '../../api/photoCities';
import type {CityService} from '../../types/api/setting';
import {field, link, primary, credit} from './CityForms';
import {message} from './useCityLibrary';

export function ServiceCard({initial, done}: {initial: CityService; done: (config: CityService) => void}) {
    const [draft, set] = useState(initial);
    const [note, setNote] = useState('');
    const [busy, setBusy] = useState(false);
    const change = (patch: Partial<CityService>) => { set({...draft, ...patch}); setNote(''); };
    const run = async (probe: boolean) => {
        setBusy(true);
        try {
            if (probe) await probeService(draft.username.trim());
            else done(await saveService({...draft, username: draft.username.trim()}));
            setNote(probe ? '连接成功' : '配置已保存');
        } catch (e) {setNote(message(e));} finally {setBusy(false);}
    };
    return <section className="space-y-4 bg-white rounded-2xl border border-slate-200 p-6 shadow-sm">
        <h3 className="flex items-center gap-2 font-bold text-slate-800"><Globe2 size={19} className="text-orange-500"/>GeoNames 在线地理服务</h3>
        <fieldset className="space-y-4 text-sm" disabled={busy}>
            <div className="flex flex-wrap gap-5">
                {(['enabled', 'autoGps'] as const).map(key => <label key={key} className="flex items-center gap-2">
                    <input type="checkbox" className="accent-orange-500" checked={draft[key]}
                        disabled={key === 'autoGps' && !draft.enabled} onChange={e => change({[key]: e.target.checked})}/>
                    {key === 'enabled' ? '启用在线查询' : '上传时自动识别 GPS'}
                </label>)}
            </div>
            <div className="flex flex-wrap items-center gap-3">
                <input className={field + ' min-w-32 flex-1'} value={draft.username} maxLength={100} placeholder="GeoNames 用户名"
                    onChange={e => change({username: e.target.value})}/>
                <button className={link} disabled={!draft.username.trim()} onClick={() => run(true)}>测试连接</button>
                <button className={primary} disabled={draft.enabled && !draft.username.trim()} onClick={() => run(false)}>保存配置</button>
            </div>
        </fieldset>
        <p className="text-xs leading-5 text-slate-500">这两个开关对所有账号生效。在线搜索会发送关键词，反查会发送坐标，不向 GeoNames 发送照片。自动识别到的新城市会保留在地点库。{credit}</p>
        {(busy || note) && <p role="status" className="text-sm text-slate-600">{busy ? '处理中…' : note}</p>}
    </section>;
}
