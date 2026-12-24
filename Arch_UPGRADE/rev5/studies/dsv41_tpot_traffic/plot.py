"""Exportable scientific figure; plots budgets, never missing A times as zero."""
def plot(d, out):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    plt.rcParams.update({'font.size':10, 'axes.spines.top':False, 'axes.spines.right':False,
                         'svg.fonttype':'none'})
    rows = sorted(d['schemes']['current10']['mean']['rows'],key=lambda r:r['increment_subtotal_ms'])
    fig,(ax,bx)=plt.subplots(1,2,figsize=(15,6),gridspec_kw={'width_ratios':[2.2,1]},layout='constrained')
    left=[0]*len(rows)
    for key,label,color in [('F_local_ms','F local service','#2965a0'),('link_ms','Host-F serialization','#e79530'),
                            ('proxy_pack_ms','GPU pack proxy','#3d927e'),('proxy_copy_ms','GPU-Host copy proxy','#9b7fb5')]:
        values=[r[key] for r in rows]
        ax.barh(range(len(rows)),values,left=left,label=label,color=color,height=.7)
        left=[a+b for a,b in zip(left,values)]
    ax.set_yticks(range(len(rows)),[r['operator'] for r in rows])
    ax.set_xlabel('Added known cost (ms / token), serial budget')
    ax.set_title('Migrated operators: partial latency accounting',loc='left',fontweight='bold')
    ax.legend(loc='lower right',fontsize=8)
    ax.set_axisbelow(True);ax.grid(axis='x',alpha=.18)
    for y,v in enumerate(left):ax.text(v+.12,y,f'{v:.2f}',va='center',fontsize=8)
    ax.set_xlim(0,max(left)*1.17)
    names=['ffn-only','gu8','current10']; h=d['historical_baseline']
    down=[(h['input_bytes_per_token']+d['schemes'][s]['mean']['increment']['H2F_bytes'])/1e6 for s in names]
    up=[(h['output_bytes_per_token']+d['schemes'][s]['mean']['increment']['F2H_bytes'])/1e6 for s in names]
    bx.bar(names,down,label='Host -> F',color='#2965a0')
    bx.bar(names,up,bottom=down,label='F -> Host',color='#e79530')
    for i,v in enumerate([a+b for a,b in zip(down,up)]):bx.text(i,v+.4,f'{v:.3f}',ha='center',fontsize=9)
    bx.set_ylim(0,29);bx.set_ylabel('MB / token (decimal)');bx.legend(loc='upper left',fontsize=8)
    bx.set_title('Host-F full-relay payload budget',loc='left',fontweight='bold')
    bx.set_axisbelow(True);bx.grid(axis='y',alpha=.18)
    fig.suptitle(f"DeepSeek-V4.1-Flash | B=1, context={d['conditions']['initial_context']}, R=4, {d['conditions']['frequency_mhz']:g} MHz | two-phase mean",fontweight='bold')
    fig.text(.5,-.035,'Not measured TPOT/PCIe: retained A compute, K merge, actual tree/HDMA and CPU packet work are unknown.\nGPU proxies come from old V3.2 RTX 6000D probes; raw-GU full-model mapping is unverified.',ha='center',fontsize=9,color='#555555')
    fig.savefig(out/'breakdown.png',dpi=160,bbox_inches='tight')
    fig.savefig(out/'breakdown.svg',bbox_inches='tight')
    plt.close(fig)
