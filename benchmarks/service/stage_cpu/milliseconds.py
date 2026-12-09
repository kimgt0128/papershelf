"""Direct ms per paper, per fully recorded stage call, and per fixed 5 s for shared helper threads."""
import csv
import json
from pathlib import Path
import numpy as np
from report import OUT,RUN,WORKERS,save_csv,state_values,trace_trial
from analyze import primary
from figures import setup,plt,BLUE,ORANGE,GREY,LIGHT,PALE
import matplotlib.ticker as mtick

STAGES=[("input","모델 입력"),("onnx","ONNX 계산"),("output","모델 출력"),
        ("prepare","DB 행 준비"),("insert","DB INSERT"),("commit","벡터 DB 커밋")]


def get(path):
    return json.loads(path.read_text())


def number(value):
    return f"{value:,.2f}" if abs(value)<10 else f"{value:,.1f}"


def signed(value):
    return ("+" if value>0 else "−" if value<0 else "")+number(abs(value))


def panels(title,sub):
    setup()
    fig,axes=plt.subplots(2,3,figsize=(12,7.2))
    fig.subplots_adjust(left=.075,right=.965,bottom=.16,top=.80,wspace=.42,hspace=.72)
    fig.text(.05,.96,title,fontsize=19,va="top")
    fig.text(.05,.89,sub,fontsize=11,color=GREY,va="top")
    for ax in axes.flat:
        ax.set_axisbelow(True)
        ax.tick_params(length=0,pad=4,labelsize=9)
    return fig,axes.flat


def save(fig,name,foot):
    fig.text(.05,.037,foot,fontsize=9.5,color=GREY)
    fig.savefig(OUT/name,dpi=150);plt.close(fig)


def compare_papers(data):
    fig,axes=panels("4 → 8워커에서 논문 한 편의 처리시간 변화",
                    "같은 300편 평균 · 단위 ms/편 · 각 패널의 가로축은 0에서 시작하며 단계별 범위가 다릅니다.")
    for ax,(key,name) in zip(axes,STAGES):
        v=[data[w][key+"_paper_ms"] for w in (4,8)]
        ax.barh([1,0],v,color=[LIGHT,BLUE],height=.43)
        ax.set_yticks([1,0],["4워커","8워커"]);ax.set_ylim(-.55,1.55)
        limit=max(v)*1.43;ax.set_xlim(0,limit);ax.xaxis.set_major_locator(mtick.MaxNLocator(nbins=3))
        ax.grid(axis="x",color=PALE,lw=.65)
        for y,value in zip([1,0],v):ax.text(value+limit*.018,y,number(value),va="center",fontsize=9)
        ax.set_title(name,loc="left",fontsize=12,pad=9);ax.set_title(signed(v[1]-v[0])+" ms",loc="right",color=BLUE,fontsize=10,pad=9)
    save(fig,"08-paper-ms-4-to-8.png","각 논문에 속한 배치 시간을 모두 더한 값입니다. 오른쪽 제목은 8워커 시간에서 4워커 시간을 뺀 값입니다.")


def slope(data,field,title,subtitle,outfile):
    slopes([(name,[data[w][key+"_"+field] for w in WORKERS]) for key,name in STAGES],title,subtitle,outfile)


def slopes(series,title,subtitle,outfile):
    fig,axes=panels(title,subtitle)
    x=np.arange(5)
    for ax,(name,absolute) in zip(axes,series):
        base=absolute[WORKERS.index(4)]
        vals=np.array(absolute)-base
        ax.grid(axis="y",color=PALE,lw=.7);ax.axhline(0,color=GREY,lw=.8)
        ax.plot(x,vals,lw=1.6,color=BLUE,marker="o",ms=4)
        ax.set_xticks(x,[str(w) for w in WORKERS]);ax.set_xlim(-.42,4.42)
        low,high=min(vals),max(vals);span=max(high-low,.05)
        ax.set_ylim(min(low,0)-span*.27,max(high,0)+span*.29)
        ax.yaxis.set_major_locator(mtick.MaxNLocator(nbins=4))
        ax.set_title(name,loc="left",fontsize=12,pad=8)
        ax.set_title("기준 "+number(base)+" ms",loc="right",color=GREY,fontsize=9,pad=8)
        for i,v in enumerate(vals):
            ax.annotate(signed(v) if v else "0",(i,v),xytext=(0,5 if v>=0 else -6),textcoords="offset points",
                        ha="center",va="bottom" if v>=0 else "top",fontsize=8,color=BLUE if i!=2 else GREY)
    fig.text(.52,.09,"동시 적재 워커 수",ha="center",fontsize=11)
    save(fig,outfile,"세로축은 해당 단계의 4워커 대비 변화량(ms)입니다. 양수는 더 긴 시간, 음수는 더 짧은 시간입니다.")


def call_comparison(data):
    fig,axes=panels("4 → 8워커에서 한 번의 호출은 몇 ms였나",
                    "Java 적재 스레드 · 시작과 종료를 모두 관측한 호출만 평균 · 단위 ms/호출")
    fig.subplots_adjust(bottom=.19)
    for ax,(key,name) in zip(axes,STAGES):
        for y,w in enumerate((8,4)):
            row=data[w];start=0
            for stat,color in [("run_call_ms",BLUE),("ready_call_ms",ORANGE),("rest_call_ms",PALE)]:
                val=row[key+"_"+stat];ax.barh(y,val,left=start,height=.42,color=color);start+=val
            ax.text(start,y," "+number(start),va="center",fontsize=9)
        a,b=(data[w][key+"_ready_call_ms"] for w in (4,8))
        ax.set_title(name,loc="left",fontsize=12,pad=9)
        ax.set_yticks([1,0],["4워커","8워커"]);ax.set_ylim(-.55,1.55)
        ax.set_xlim(0,max(data[w][key+"_elapsed_call_ms"] for w in (4,8))*1.42)
        ax.grid(axis="x",color=PALE,lw=.6);ax.xaxis.set_major_locator(mtick.MaxNLocator(nbins=3))
        ax.text(0,-.22,f"CPU 대기  {number(a)} → {number(b)}  ({signed(b-a)} ms)",transform=ax.transAxes,fontsize=9,color=ORANGE,va="top")
    from matplotlib.patches import Patch
    fig.legend(handles=[Patch(color=BLUE,label="CPU 실행"),Patch(color=ORANGE,label="CPU 차례 대기"),Patch(color=PALE,label="블록·기타")],
               loc="lower center",bbox_to_anchor=(.5,.055),frameon=False,ncol=3,fontsize=10)
    save(fig,"10-call-ms-4-to-8.png","배치 단위로 측정했고 벡터 커밋은 논문당 1회입니다. 수치가 클수록 그 호출이 오래 걸렸습니다.")


def paper_data(workers):
    data={}
    for w in workers:
        trial=RUN/f"r1-w{w}"
        m=get(trial/"metrics.json") if (trial/"metrics.json").exists() else primary(trial)
        data[w]={k+"_paper_ms":1000*m["sums"][k]/m["papers"] for k in ["window","model","metadata_commit",*[k for k,_ in STAGES]]}
        for k,_ in STAGES:data[w][k+"_paper_cpu_ms"]=1000*m["sums"][k+"_cpu"]/m["papers"]
    return data


def overview(p):
    """Put the measured time and its signed difference beside every bar."""
    rows=[]
    for w in WORKERS:
        metrics=get(RUN/f"r1-w{w}"/"metrics.json")
        rows.append(dict(workers=w,elapsed_ms=1000*metrics["elapsed"],embed_paper_ms=p[w]["window_paper_ms"],
                         onnx_paper_ms=p[w]["onnx_paper_ms"],
                         db_paper_ms=sum(p[w][k+"_paper_ms"] for k in ("prepare","insert","commit"))))
    fields=[("elapsed_ms","300편 전체 완료","ms"),("embed_paper_ms","논문 한 편의 임베딩 전체","ms/편"),
            ("onnx_paper_ms","임베딩 중 ONNX 모델 계산","ms/편"),("db_paper_ms","논문 한 편의 벡터 DB 저장","ms/편")]
    base=next(row for row in rows if row["workers"]==4)
    for row in rows:
        for k,_,_ in fields:row[k+"_delta_vs4"]=row[k]-base[k]
    save_csv(OUT/"요약-4워커대비-ms.csv",rows)
    setup()
    fig=plt.figure(figsize=(12,7.15))
    grid=fig.add_gridspec(2,2,left=.087,right=.973,bottom=.13,top=.79,wspace=.23,hspace=.69)
    fig.text(.05,.955,"워커별 실제 시간과 4워커 대비 변화",fontsize=21,va="top")
    fig.text(.05,.881,"같은 논문 300편과 벡터 32,881개 · 첫 측정 · 차이가 양수이면 더 오래 걸렸습니다.",fontsize=11,color=GREY,va="top")
    for cell,(key,title,unit) in zip(grid,fields):
        layout=cell.subgridspec(1,2,width_ratios=[1.30,1],wspace=.03)
        ax=fig.add_subplot(layout[0]);numbers=fig.add_subplot(layout[1],sharey=ax)
        colors=[BLUE if row["workers"]==4 else LIGHT for row in rows]
        y=np.arange(len(rows))[::-1]
        ax.barh(y,[r[key] for r in rows],color=colors,height=.43)
        ax.set_ylim(-.55,4.55);ax.set_yticks(y,[f"{r['workers']}워커" for r in rows])
        ax.set_xlim(0,max(r[key] for r in rows)*1.05);ax.tick_params(axis="both",length=0,labelsize=9,pad=3)
        ax.set_axisbelow(True);ax.grid(axis="x",color=PALE,lw=.7)
        ax.xaxis.set_major_locator(mtick.MaxNLocator(nbins=3));ax.xaxis.set_major_formatter(mtick.StrMethodFormatter("{x:,.0f}"))
        ax.set_title(title+" ("+unit+")",loc="left",pad=15,fontsize=13)
        numbers.set_axis_off()
        for col,heading in ((.48,"실제 시간"),(1,"4워커 대비")):
            numbers.text(col,1.055,heading,ha="right",transform=numbers.transAxes,color=GREY,fontsize=9)
        for yi,row in zip(y,rows):
            baseline=row["workers"]==4
            a=row[key];d=row[key+"_delta_vs4"]
            fmt=",.0f" if key=="elapsed_ms" else ",.1f"
            for col,val in ((.48,format(a,fmt)),(1,"기준" if baseline else ("+" if d>0 else "−")+format(abs(d),fmt))):
                numbers.text(col,yi,val,transform=numbers.get_yaxis_transform(),va="center",ha="right",
                             color=BLUE if baseline else "#26323a",fontsize=10)
    save(fig,"00-worker-ms.png","ONNX는 임베딩 전체에 포함됩니다. 벡터 DB 저장은 행 준비, JDBC INSERT, 벡터 커밋을 더한 값입니다.")


def call_data(workers):
    data={};helper={}
    for w in workers:
        t=get(trace_trial(w)/"system/complete-calls.json");row={}
        for k,_ in STAGES:
            n=t["completeCalls"][k];s=state_values(t["seconds"][k])
            for field,value in [("elapsed",s["thread_seconds"]),("run",s["run_seconds"]),("ready",s["ready_seconds"]),
                                ("rest",s["thread_seconds"]-s["run_seconds"]-s["ready_seconds"])]:
                row[k+"_"+field+"_call_ms"]=value*1000/n
            row[k+"_calls"]=n
        data[w]=row
        s=state_values(t["seconds"]["helper_fixed_5s"])
        helper[w]={"run_ms":1000*s['run_seconds'],"ready_ms":1000*s['ready_seconds'],
                   "blocked_ms":1000*s['blocked_seconds'],"other_ms":1000*s['other_seconds']}
    return data,helper


def repeat_differences():
    rows=[]
    for n in (1,2,3):
        roots=[RUN/f"r{n}-w{w}" for w in (4,8)]
        if not all((r/"result.json").exists() for r in roots):continue
        row={"round":n,"trace":n==1}
        for w,r in zip((4,8),roots):
            m=get(r/"metrics.json") if (r/"metrics.json").exists() else primary(r)
            row[f"elapsed_w{w}_ms"]=1000*m["elapsed"]
            row[f"embed_w{w}_ms"]=1000*m["sums"]["window"]/m["papers"]
        for key in ("elapsed","embed"):row[key+"_delta_ms"]=row[f"{key}_w8_ms"]-row[f"{key}_w4_ms"]
        rows.append(row)
    if not rows:return []
    save_csv(OUT/"반복-4대8-ms.csv",rows)
    setup()
    fig,axes=plt.subplots(1,2,figsize=(12,4.8))
    fig.subplots_adjust(left=.105,right=.965,top=.73,bottom=.23,wspace=.34)
    fig.text(.05,.95,"4 → 8워커 시간 차이가 반복 측정에서도 같았나",va="top",fontsize=19)
    fig.text(.05,.852,"막대는 각 회차의 8워커 시간에서 같은 회차의 4워커 시간을 뺀 값입니다.",va="top",fontsize=11,color=GREY)
    for ax,key,title in zip(axes,("elapsed","embed"),("300편 완료시간 차이 (ms)","논문당 임베딩 시간 차이 (ms/편)")):
        vals=[r[key+"_delta_ms"] for r in rows]
        lo=min([0,*vals]);hi=max([0,*vals]);span=max(1,hi-lo)
        ax.set_xlim(lo-.25*span,hi+.29*span);ax.axvline(0,color=GREY,lw=.8)
        ax.grid(axis="x",color=PALE,lw=.7);ax.set_axisbelow(True)
        y=np.arange(len(rows))[::-1]
        ax.barh(y,vals,color=BLUE,height=.4)
        ax.set_yticks(y,[f"{r['round']}회" for r in rows]);ax.tick_params(length=0,pad=4)
        ax.set_ylim(-.6,len(rows)-.4);ax.xaxis.set_major_locator(mtick.MaxNLocator(nbins=4))
        ax.xaxis.set_major_formatter(mtick.StrMethodFormatter("{x:,.0f}"))
        ax.set_title(title,loc="left",pad=12,fontsize=12)
        for yy,v in zip(y,vals):
            ax.annotate(signed(v),(v,yy),xytext=((4 if v>=0 else -4),0),textcoords="offset points",
                        fontsize=10,va="center",ha="left" if v>=0 else "right")
    save(fig,"14-repeat-ms.png","입력 논문과 적재 결과는 매회 같습니다. 첫 회에는 중간에 System Trace·JFR를 기록했고, 2·3회에는 기록하지 않았습니다.")
    return rows


def compare(workers=(4,8),traced=True):
    OUT.mkdir(exist_ok=True,parents=True)
    p=paper_data(workers);compare_papers(p)
    if set(workers)==set(WORKERS):overview(p)
    if not traced:return
    c,helpers=call_data(workers);call_comparison(c)
    if set(workers)!=set(WORKERS):return
    slope(p,"paper_ms","논문 한 편의 경과시간 · 4워커 대비 변화","같은 논문 300편의 단계별 평균 · 단위 ms/편","09-paper-ms-delta.png")
    slope(c,"ready_call_ms","CPU 차례를 기다린 시간 · 4워커 대비 변화","Java 적재 스레드 · 추적에서 완전히 관측한 호출의 평균 · 단위 ms/호출","11-cpu-wait-ms-delta.png")
    slope(c,"run_call_ms","실제로 CPU를 쓴 시간 · 4워커 대비 변화","Java 적재 스레드 · 추적에서 완전히 관측한 호출의 평균 · 단위 ms/호출","12-cpu-run-ms-delta.png")
    rows=[]
    for w in WORKERS:
        for k,name in STAGES:
            r={"workers":w,"paper_trial":f"r1-w{w}","cpu_trial":trace_trial(w).name,"stage":k,"stage_ko":name,"complete_calls":c[w][k+"_calls"]}
            for d,fields in [(p,["paper_ms","paper_cpu_ms"]),(c,["elapsed_call_ms","run_call_ms","ready_call_ms","rest_call_ms"])]:
                for f in fields:
                    r[f]=d[w][k+"_"+f];r[f+"_delta_vs4"]=r[f]-d[4][k+"_"+f]
            rows.append(r)
    save_csv(OUT/"4워커대비-ms.csv",rows)
    helper_rows=[]
    for w,h in helpers.items():
        row={"workers":w,"cpu_trial":trace_trial(w).name,"trace_window_ms":5000,**h}
        row.update({k+"_delta_vs4":v-helpers[4][k] for k,v in h.items()});helper_rows.append(row)
    save_csv(OUT/"보조스레드-5초-ms.csv",helper_rows)
    timing={}
    for w in WORKERS:
        m=get(RUN/f"r1-w{w}"/"metrics.json");s=m["sums"]
        timing[w]={"whole_ms":1000*m["elapsed"],"vector_ms":1000*m["elapsed"]/m["vectors"],
                   "slot_embed_ms":1000*s["window"]/w,"slot_db_ms":1000*sum(s[k] for k in ["prepare","insert","commit"])/w,
                   "helper_run_ms":helpers[w]["run_ms"],"helper_ready_ms":helpers[w]["ready_ms"]}
    timing_rows=[]
    for w,r in timing.items():
        row={"workers":w,**r};row.update({k+"_delta_vs4":v-timing[4][k] for k,v in r.items()});timing_rows.append(row)
    save_csv(OUT/"전체-슬롯-4워커대비-ms.csv",timing_rows)
    labels=[("whole_ms","300편 완료"),("vector_ms","벡터 1개당"),("slot_embed_ms","워커당 임베딩"),
            ("slot_db_ms","워커당 벡터 저장"),("helper_run_ms","보조 CPU 실행"),("helper_ready_ms","보조 CPU 대기")]
    slopes([(name,[timing[w][key] for w in WORKERS]) for key,name in labels],"4워커 대비 전체·워커당·보조 스레드 시간 변화",
           "단위 ms · 워커당 시간은 단계별 누적시간 ÷ 워커 수 · 보조 스레드 시간은 같은 5,000ms 동안 8개 스레드의 합계입니다.","13-total-slot-helper-ms.png")
    write_ms_report(p,c,helpers,repeat_differences())


def write_ms_report(p,c,helpers,repeats):
    lines=["# 4워커 대비 직접 측정한 시간 변화","","각 조건에서 4워커 값을 뺀 차이를 표시했다. 양수면 더 오래 걸렸고 음수면 더 빨랐다.",
           "","![워커별 실제 시간과 4워커 대비 차이](00-worker-ms.png)","","[요약 그래프 수치 CSV](요약-4워커대비-ms.csv)",
           "","## 같은 300편의 논문당 경과시간","",
           "| 단계 | 4워커(ms/편) | 8워커(ms/편) | 차이(ms/편) |","|---|---:|---:|---:|"]
    for k,name in [("window","임베딩 전체"),("model","모델 호출"),*STAGES,("metadata_commit","메타데이터 커밋")]:
        a,b=[p[w][k+"_paper_ms"] for w in (4,8)]
        lines.append(f"| {name} | {a:,.2f} | {b:,.2f} | {b-a:+,.2f} |")
    lines+=["","임베딩 전체에는 모델 호출이, 모델 호출에는 입력·ONNX·출력이 포함된다. 이 행들을 서로 합산하면 중복된다.",
            "","![논문당 단계별 절대시간](08-paper-ms-4-to-8.png)","","### 1·2·4·8·16워커의 실측 시간과 증감","","각 칸은 ms/편, 괄호는 4워커 대비 차이다.","",
            "| 단계 | 1워커 | 2워커 | 4워커 기준 | 8워커 | 16워커 |","|---|---:|---:|---:|---:|---:|"]
    for k,name in [("window","임베딩 전체"),("model","모델 호출"),*STAGES,("metadata_commit","메타데이터 커밋")]:
        field=k+"_paper_ms"
        cells=[f"{p[w][field]:,.2f} ({p[w][field]-p[4][field]:+,.2f})" if w!=4 else f"{p[w][field]:,.2f}" for w in WORKERS]
        lines.append("| "+" | ".join([name,*cells])+" |")
    lines+=["","![전체 조건의 4워커 대비 차이](09-paper-ms-delta.png)",
            "","## 완전히 추적한 Java 호출당 시간","","| 단계 | 표본 수 4 / 8 | 4워커 CPU 실행 → 8워커(ms/호출) | 실행 차이 | 4워커 CPU 대기 → 8워커(ms/호출) | 대기 차이 |",
            "|---|---:|---:|---:|---:|---:|"]
    for k,name in STAGES:
        a,b=c[4],c[8]
        run=k+"_run_call_ms";ready=k+"_ready_call_ms"
        lines.append(f"| {name} | {a[k+'_calls']} / {b[k+'_calls']} | {a[run]:,.2f} → {b[run]:,.2f} | {b[run]-a[run]:+,.2f} | {a[ready]:,.2f} → {b[ready]:,.2f} | {b[ready]-a[ready]:+,.2f} |")
    for w in WORKERS:
        if trace_trial(w).name!=f"r1-w{w}":
            lines+=["",f"{w}워커 CPU 표본은 첫 추적의 저장 실패로 같은 300편을 다시 적재한 `{trace_trial(w).name}`에서 측정했다. 위의 논문당 경과시간은 첫 실행 값이다."]
    lines+=["","각 호출의 실제 시작·종료와 OS 스레드 상태의 겹친 구간을 더했다. 앞뒤가 잘린 호출은 제외했다. 이 표는 표본 평균이며 워커별로 포착된 논문과 배치 길이가 다를 수 있다. 긴 호출은 짧은 추적 창에서 덜 포착될 수 있다. 위의 300편 전수 평균이나 표본 전체 비율과 분모가 다르다.",
            "","![호출당 실제 CPU 실행과 대기](10-call-ms-4-to-8.png)","","![호출당 CPU 대기시간 변화](11-cpu-wait-ms-delta.png)","","![호출당 CPU 실행시간 변화](12-cpu-run-ms-delta.png)",
            "","## 모델 보조 스레드의 같은 5초","","각 조건의 유효 추적 창 중앙 5,000ms 동안 세션 보조 스레드들의 실제 시간을 더했다. 여러 스레드가 동시에 기여하므로 합계는 5,000ms보다 클 수 있다. 이 수치를 논문 한 편이나 모델 호출 한 번에 배분하지 않았다.",
            "","| 워커 | CPU 실행(ms) | 4워커 대비 | CPU 차례 대기(ms) | 4워커 대비 |","|---:|---:|---:|---:|---:|"]
    for w in WORKERS:
        r=helpers[w];base=helpers[4];lines.append(f"| {w} | {r['run_ms']:,.1f} | {r['run_ms']-base['run_ms']:+,.1f} | {r['ready_ms']:,.1f} | {r['ready_ms']-base['ready_ms']:+,.1f} |")
    lines+=["","![4워커 대비 전체·워커당·보조 스레드 시간 차이](13-total-slot-helper-ms.png)","",
            "## 4→8워커 반복 측정","","| 회차 | 4워커 완료(ms) | 8워커 완료(ms) | 차이(ms) | 임베딩 차이(ms/편) |","|---:|---:|---:|---:|---:|"]
    for r in repeats:
        lines.append(f"| {r['round']} | {r['elapsed_w4_ms']:,.0f} | {r['elapsed_w8_ms']:,.0f} | {r['elapsed_delta_ms']:+,.0f} | {r['embed_delta_ms']:+,.1f} |")
    lines+=["","![반복 실행별 시간 차이](14-repeat-ms.png)","","[반복 실행별 원자료](반복-4대8-ms.csv)","",
            "[단계별 ms 원자료](4워커대비-ms.csv) · [전체·슬롯 시간 원자료](전체-슬롯-4워커대비-ms.csv) · [보조 스레드 원자료](보조스레드-5초-ms.csv) · [전체 실험 결과](결과.md)"]
    (OUT/"4워커대비-ms.md").write_text("\n".join(lines)+"\n")

if __name__=="__main__":compare(WORKERS)
