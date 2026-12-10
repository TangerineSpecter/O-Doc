import type {DecisionProcessGuide} from './decisionProcessTypes';

/** Render the supplied sequence verbatim; never infer links or decisions from step indexes (including hourly replenishment, group reservations and repeated promotion choices). */
export function DecisionProcessSteps({guide}: {guide: DecisionProcessGuide}) {
    return <div className="space-y-5">
        <p className="text-sm leading-6 text-slate-600">{guide.introduction}</p>
        <div className="flex flex-wrap gap-2 text-xs text-slate-500">
            <span className="rounded-full bg-orange-50 px-3 py-1 text-orange-700">模型选择 / 概率：有限选项或内容生成</span>
            <span className="rounded-full bg-slate-100 px-3 py-1">系统判断 / 执行：条件过滤、保护、概率抽签、到期维护与业务结算</span>
        </div>
        <ol aria-label="执行步骤和条件分支" className="space-y-3">
            {guide.steps.map((step, index) => <li key={`${index}-${step.title}`} className="rounded-2xl border border-slate-200 bg-white p-4">
                <div className="flex items-start gap-3">
                    <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-slate-100 text-xs font-semibold tabular-nums text-slate-600">{index + 1}</span>
                    <div className="min-w-0 flex-1">
                        <div className="flex flex-wrap items-center gap-2">
                            <h3 className="text-sm font-bold text-slate-800">{step.title}</h3>
                            <span className={`rounded-md px-2 py-0.5 text-xs ${step.role === '模型选择' ? 'bg-orange-50 text-orange-700' : 'bg-slate-100 text-slate-600'}`}>{step.role}</span>
                        </div>
                        <p className="mt-2 text-xs leading-6 text-slate-600">{step.detail}</p>
                        {(step.input || step.options || step.repeat || step.branch) && <dl className="mt-3 space-y-2 border-t border-slate-100 pt-3 text-xs leading-5">
                            {([['本步输入', step.input], ['合法选项', step.options], ['重复与结束', step.repeat], ['条件分支', step.branch]] as const).map(([label, value]) => value && <div key={label} className="grid gap-1 sm:grid-cols-[5rem_minmax(0,1fr)]"><dt className="font-medium text-slate-500">{label}</dt><dd className="min-w-0 break-words text-slate-600">{value}</dd></div>)}
                        </dl>}
                    </div>
                </div>
            </li>)}
        </ol>
        {guide.loop && <p className="rounded-xl border border-orange-100 bg-orange-50 p-3 text-xs leading-6 text-orange-800">循环与接续：{guide.loop}</p>}
        <section aria-label="执行边界" className="space-y-3 rounded-2xl border border-slate-200 bg-slate-50 p-4">
            <h3 className="text-sm font-bold text-slate-800">执行边界与恢复</h3>
            {guide.notes.map(note => <div key={note.title}><h4 className="text-xs font-semibold text-slate-700">{note.title}</h4><p className="mt-1 text-xs leading-6 text-slate-600">{note.detail}</p></div>)}
            {guide.upcoming && <p className="border-t border-slate-200 pt-3 text-xs leading-6 text-slate-600">当前限制：{guide.upcoming}</p>}
        </section>
        <p className="text-xs text-slate-500">发帖配额流程核对：2026-11-10，按目标周期过滤候选及要求，本机开启自动执行时才重排已达限的待执行意向，配额跳过记休息并保留原记录。大乐透整日校验共享票额和资金，准备时购票意向失效则单独重选；逐位选号按模型概率抽签。关系v2流程核对：2026-10-30，点赞仅增加熟悉度，回复不重复结算自身发言，忽略/延期独立判断来信感受。帖子评分流程核对：2026-10-30，普通模型先生成评论与原文评价依据，决策模型独立选择1～10分；评分失败不提交互动。探索历史流程核对：2026-11-06，未出发活动不计战斗；缺少出发事实的历史保留为缺口，其他完整场次经校验后按配置窗口清理（默认 7 天）。其他流程按代码核对：2026-10-27。自由活动的模型概率与系统抽签、冒险方式与每次模型选择独立列出；大乐透日程输入包含近三期本人参与、最高奖档与实际到账奖金，结合性格自主选择；逐位选号包含本期已出票统计与近三期开奖；系统自动执行、跳过条件与循环上限按对应步骤说明；库存策略核对：2026-11-06，按用途目标每日复核，同用途与未执行承诺取较大值，锻造需求去重叠加；保留与处置星级顺序分别选择，材料出售取消99件限制，逐题答案参与同步；兜底全量补扫每位居民最多每5分钟一次，到期返还失败退避10分钟，交易仍核验实时状态。市场按小时汇总可穿戴装备，进场后先逐件比较暂选，戒指明确替换位置，主副手组合独立决策；比较完成才统一成交，中断进度参与同步，已购未穿装备也作为基准，不按属性提升过滤。探索地点和装备比较输入包含实际怪物元素、已配置抗性及装备元素；药剂数量输入仅补充当前血蓝/上限与最近一趟已结算探索的数字摘要，不传战报，缺失实际回血事件时标为未知。红药数量大于0时独立选择档位，0瓶跳过；同档库存优先，不足采购同档，余额不足缩量不换档。探索边界包含倒地休整30分钟后生命恢复至100%（法力仍按普通闲置规则恢复）、精英／Boss基础削弱、组队1.1／1.3／1.5倍难度及原经验奖励与旧目录冻结规则，牧师系基础法杖与旧装备冻结权限、狂战士双手剑吸血的触发、扣血口径与恢复顺序，以及不屈分档减伤的临界血线与封顶、吟游诗人的乐曲互斥和节拍／共振／余音结算。</p>
    </div>;
}
