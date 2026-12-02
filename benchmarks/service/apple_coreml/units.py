"""Short matched device-allowance comparison, run separately from the 300-paper study."""
import os
import re
import subprocess
from measure import BOOT,JDK,ROOT,RUN,SHARDS,write

def run():
    dest=RUN/"compute-units"
    dest.mkdir(parents=True,exist_ok=True)
    cls=RUN/"classes"
    cp=os.pathsep.join(map(str,(cls,BOOT/"classes",BOOT/"lib/*")))
    rows=[]
    for n,order in ((1,("onnx","cpuonly","cpuandgpu")),(2,("cpuandgpu","cpuonly","onnx"))):
        for label in order:
            backend="cpu" if label=="onnx" else "coreml"
            units="CPUOnly" if label=="cpuonly" else "CPUAndGPU"
            opts=["-Dbench.provider="+backend,"-Dbench.units="+units,"-Dbench.format=NeuralNetwork"]
            log=dest/f"r{n}-{label}.log"
            with log.open("w") as out:
                subprocess.run([JDK/"bin/java","-Xms512m","-Xmx4g","-XX:ErrorFile="+str(dest/"hs_err_pid%p.log"),
                                *opts,"-cp",cp,"io.github.kimgt0128.papershelf.index.EmbedTrial",SHARDS,"units"],
                               cwd=ROOT,stdout=out,stderr=subprocess.STDOUT,check=True,timeout=240)
            raw=log.read_text()
            papers=re.findall(r"^SAMPLE_PAPER (\S+)$",raw,re.M)
            m=re.search(r"SAMPLE_RESULT vectors=(\d+) elapsedNs=(\d+)",raw)
            assert m and len(set(papers))==4
            nodes=re.search(r"partitions supported by CoreML: (\d+) number of nodes in the graph: (\d+) number of nodes supported by CoreML: (\d+)",raw)
            if backend=="coreml":assert nodes and tuple(map(int,nodes.groups()))==(49,323,231)
            row=dict(repeat=n,condition=label,elapsedMs=int(m[2])/1e6,vectors=int(m[1]),papers=papers)
            rows.append(row)
            print(n,label,round(row["elapsedMs"]),flush=True)
    assert len({tuple(r["papers"]) for r in rows})==len({r["vectors"] for r in rows})==1
    write(dest/"result.json",rows)

if __name__=="__main__":run()
