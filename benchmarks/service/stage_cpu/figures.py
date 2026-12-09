"""Figures for the verified 300-paper worker sweep. Units refer to one paper unless specified."""
import os
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager
from matplotlib.ticker import MaxNLocator
import numpy as np

FONT = Path(os.environ.get("BENCHMARK_FONT", "/Applications/Microsoft Word.app/Contents/Resources/DFonts/gulim.ttc"))
BLUE = "#205b86"
ORANGE = "#a94d20"
GREY = "#65727d"
LIGHT = "#bac4cb"
PALE = "#e6eaed"
WORKERS = [1, 2, 4, 8, 16]
X = np.arange(len(WORKERS))


def setup():
    family = "AppleGothic"
    if FONT.is_file():
        font_manager.fontManager.addfont(FONT)
        family = font_manager.FontProperties(fname=FONT).get_name()
    plt.rcParams.update({"font.family": family, "font.size": 11, "axes.unicode_minus": False,
                         "figure.facecolor": "white", "axes.facecolor": "white",
                         "axes.spines.right": False, "axes.spines.top": False,
                         "axes.edgecolor": "#aab4bb", "axes.labelcolor": "#26323a",
                         "xtick.color": "#33434d", "ytick.color": "#52616c"})


def figure(title, sub, panels=2):
    fig, axes = plt.subplots(1, panels, figsize=(12, 5.1), squeeze=False)
    fig.subplots_adjust(left=.075, right=.98, bottom=.19, top=.72, wspace=.25)
    fig.text(.055, .94, title, fontsize=19, va="top")
    fig.text(.055, .85, sub, color=GREY, fontsize=11, va="top")
    for ax in axes[0]:
        ax.set_axisbelow(True)
        ax.grid(axis="y", color="#e4e8eb", lw=.7)
        ax.tick_params(length=0, pad=5)
        ax.set_xticks(X, [str(w) for w in WORKERS])
        ax.set_xlim(-.42, len(X)-.58)
        ax.set_xlabel("동시 적재 워커 수", labelpad=8)
        ax.yaxis.set_major_locator(MaxNLocator(nbins=5))
    return fig, axes[0]


def label(ax, text):
    ax.set_title(text, loc="left", fontsize=12, pad=10)


def single(ax, y, color=BLUE, fmt=".1f"):
    ax.plot(X, y, color=color, lw=2, marker="o", ms=4.5)
    ax.set_ylim(0, max(y)*1.23 or 1)
    for pos, val in zip(X, y):
        ax.annotate(format(val, fmt), (pos,val), xytext=(0,7), textcoords="offset points",
                    ha="center", fontsize=10, color=color)


def multi(ax, series):
    for name, vals, color, marker in series:
        ax.plot(X, vals, label=name, marker=marker, color=color, lw=1.8, ms=4.3)
    ax.set_ylim(0, max(max(vals) for _,vals,_,_ in series)*1.14 or 1)
    ax.legend(loc="upper left", fontsize=9, frameon=False)


def layered(ax, rows, keys, show_total=False):
    bottom=np.zeros(len(rows))
    for title, key, color in keys:
        heights=np.array([row[key] for row in rows])
        ax.bar(X, heights, bottom=bottom, width=.56, color=color, label=title)
        bottom+=heights
    if show_total:
        for x, total in zip(X,bottom):
            ax.annotate(f"{total:.1f}",(x,total),xytext=(0,4),textcoords="offset points",ha="center",fontsize=9)
    ax.set_ylim(0,max(bottom)*1.18 or 1)


def finish(fig, dest, note):
    fig.text(.055,.035,note,color=GREY,fontsize=10)
    fig.savefig(dest,dpi=160)
    plt.close(fig)


def make(out, data, states):
    setup()
    rows=[data[w] for w in WORKERS]
    def v(key):return [r[key] for r in rows]
    fig, (a,b)=figure("300편을 끝내는 시간과 처리량","같은 논문 300편 · 같은 벡터 32,881개 · 워커 수별 첫 실행")
    label(a,"전체 완료 시간 (초)"); single(a,v("elapsed"))
    label(b,"초당 적재한 벡터 수 (개/초)"); single(b,v("throughput"))
    finish(fig,out/"01-throughput.png","첫 작업을 제출한 시점부터 모든 작업 완료를 확인한 시점까지 측정했습니다.")

    fig,(a,b)=figure("논문 한 편의 임베딩 시간","왼쪽은 전체 임베딩 구간, 오른쪽은 모델 호출 안에서 입력과 결과를 준비한 시간입니다.")
    label(a,"논문당 평균 경과 시간 (초)")
    layered(a,rows,[("ONNX 계산","onnx",BLUE),("그 밖의 임베딩","embedding_rest",LIGHT)],True)
    label(b,"논문당 평균 경과 시간 (밀리초)")
    multi(b,[("입력 준비",v("input_ms"),GREY,"o"),("결과 정리",v("output_ms"),BLUE,"s")])
    a.legend(loc="upper left",fontsize=9,frameon=False)
    finish(fig,out/"02-embedding.png","막대 전체는 embedWindow()입니다. model.embed()와의 작은 차이까지 원자료에 따로 실었습니다.")

    fig,(a,b)=figure("벡터를 DB에 저장하는 시간","HNSW를 유지한 채 같은 벡터를 적재했습니다. 두 그래프의 세로축 단위는 밀리초입니다.")
    label(a,"JDBC 배치 INSERT · 논문당 평균 (ms)");single(a,v("insert_ms"),fmt=".0f")
    label(b,"입력 준비와 커밋 · 논문당 평균 (ms)")
    multi(b,[("벡터 행 준비",v("prepare_ms"),GREY,"o"),("벡터 커밋",v("commit_ms"),BLUE,"s"),
             ("메타데이터 커밋",v("metadata_commit_ms"),ORANGE,"^")])
    finish(fig,out/"03-db.png","JDBC 시간에는 DB 응답 대기가 포함됩니다. 커밋은 해당 PostgreSQL 드라이버 호출을 직접 측정했습니다.")

    fig,(a,)=figure("워커 한 자리당 시간을 어디에 썼나","300편에서 누적한 단계 시간을 설정 워커 수로 나눴습니다.",1)
    label(a,"슬롯당 시간 (초)")
    layered(a,rows,[("임베딩","slot_embed",BLUE),("벡터 DB 저장","slot_db",GREY),
                    ("나머지 작업·빈 시간","slot_rest",PALE)],True)
    a.legend(loc="upper center",bbox_to_anchor=(.5,1.16),ncol=3,fontsize=9,frameon=False)
    finish(fig,out/"04-worker-time.png","세 구간의 합은 전체 완료 시간입니다. 나머지에는 문서 처리·메타데이터 저장·대기 등이 포함됩니다.")

    fig,(a,b)=figure("ONNX 계산 중 CPU 실행과 차례 대기","각 300편 실행의 중간 System Trace 표본 · 각 스레드 그룹의 누적 시간 대비 비율")
    for ax,key,title in [(a,"onnx","호출한 Java 적재 스레드"),(b,"helper_onnx","같은 모델의 ONNX 보조 스레드")]:
        label(ax,title+" (%)")
        portion=[states[w][key] for w in WORKERS]
        layered(ax,portion,[("CPU 실행","run_pct",BLUE),("CPU 차례 대기","ready_pct",ORANGE),
                            ("블록·기타","rest_pct",PALE)])
        ax.set_ylim(0,100);ax.set_yticks([0,25,50,75,100])
        for pos,r in enumerate(portion):
            if r["ready_pct"]>=8:ax.text(pos,r["run_pct"]+r["ready_pct"]/2,f'{r["ready_pct"]:.0f}%',ha="center",va="center",fontsize=9,color="white")
    fig.legend(*a.get_legend_handles_labels(),loc="lower center",bbox_to_anchor=(.5,.062),
               frameon=False,ncol=3,fontsize=9)
    finish(fig,out/"05-cpu-wait.png","CPU 차례 대기는 Runnable과 Preempted를 합친 값입니다. 보조 스레드의 동시 실행 시간은 논문 사이에 겹칩니다.")

    fig,(a,b)=figure("모델은 CPU를 얼마나 쓰고 무엇을 계산했나","왼쪽은 300편 전체 CPU 누적 시간, 오른쪽은 ONNX 계산 중 CPU 호출 스택 표본입니다.")
    label(a,"평균 CPU 사용량 (코어 상당)")
    multi(a,[("JVM 전체",v("process_cores"),GREY,"o"),("ONNX 보조 스레드",v("helper_cores"),BLUE,"s"),
             ("ONNX 호출 스레드",v("caller_cores"),ORANGE,"^")])
    label(b,"행렬곱이 식별된 CPU 표본 (%)")
    multi(b,[("ONNX 보조 스레드",v("helper_matrix_pct"),BLUE,"s"),
             ("호출 스레드",v("caller_matrix_pct"),ORANGE,"^")]);b.set_ylim(0,107);b.set_yticks([0,25,50,75,100])
    finish(fig,out/"06-cpu-work.png","1코어 상당은 1초 동안 CPU 1초 사용입니다. 스택 비율은 함수 표본 개수 기준이며 경과시간 비율과 다릅니다.")
    stage_waits(out, states)


def stage_waits(out, states):
    fig,axes=figure("어느 단계에서 CPU를 기다렸나","4·8워커의 Java 호출 스레드 · 각 단계의 System Trace 표본 안에서 관측한 시간 비율")
    keys=["input","onnx","output","prepare","insert","commit"]
    labels=["모델 입력","ONNX 계산","모델 출력","DB 행 준비","DB INSERT","DB 커밋"]
    for ax,w in zip(axes,[4,8]):
        ax.clear()
        ax.set_axisbelow(True);ax.grid(axis="x",color="#e4e8eb",lw=.7)
        baseline=np.zeros(len(keys)); y=np.arange(len(keys))
        for title,stat,color in [("CPU 실행","run_pct",BLUE),("CPU 차례 대기","ready_pct",ORANGE),
                                 ("블록·기타","rest_pct",PALE)]:
            vals=np.array([states[w][k][stat] for k in keys])
            ax.barh(y,vals,left=baseline,height=.60,label=title,color=color);baseline+=vals
        onnx=states[w]["onnx"]
        ax.text(onnx["run_pct"]+onnx["ready_pct"]/2,keys.index("onnx"),f'{onnx["ready_pct"]:.1f}%',
                ha="center",va="center",color="white",fontsize=10)
        ax.set_yticks(y,labels);ax.tick_params(length=0,pad=4);ax.invert_yaxis()
        ax.set_xlim(0,100);ax.set_xticks([0,25,50,75,100]);label(ax,f"{w}워커 · 비율 (%)")
    fig.legend(*axes[0].get_legend_handles_labels(),loc="lower center",bbox_to_anchor=(.5,.065),
               frameon=False,ncol=3,fontsize=9)
    finish(fig,out/"07-stage-waits.png","DB 구간의 블록에는 응답을 기다린 시간이 포함됩니다. PostgreSQL 서버의 CPU 시간은 이 그래프 밖에 있습니다.")
