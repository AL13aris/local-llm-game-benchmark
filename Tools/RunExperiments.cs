using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Text;
using System.Threading.Tasks;
using System.Windows.Forms;
using System.Collections.Generic;
using System.Web.Script.Serialization;
using System.Collections;
using System.Linq;

// Read-only tail, including an incomplete UTF-8 character at the writer's current EOF.
class LiveLogTail
{
    public string PathName;
    long position;
    Decoder decoder=Encoding.UTF8.GetDecoder();
    public string Read(string path,out bool reset)
    {
        reset=false;
        if(String.IsNullOrEmpty(path) || !File.Exists(path)) return "";
        try {
            using(var file=new FileStream(path,FileMode.Open,FileAccess.Read,FileShare.ReadWrite|FileShare.Delete)) {
                if(path!=PathName || file.Length<position) {
                    PathName=path; position=Math.Max(0,file.Length-65536); decoder.Reset(); reset=true;
                }
                file.Seek(position,SeekOrigin.Begin);
                var bytes=new byte[65536]; var chars=new char[Encoding.UTF8.GetMaxCharCount(bytes.Length)];
                var text=new StringBuilder();
                for(int i=0;i<4;i++) {
                    int count=file.Read(bytes,0,bytes.Length); if(count==0) break;
                    position+=count;
                    int length=decoder.GetChars(bytes,0,count,chars,0,false);
                    text.Append(chars,0,length);
                }
                return text.ToString();
            }
        } catch(IOException) {} catch(UnauthorizedAccessException) {}
        return "";
    }
}

// The controller stays outside UE, so E0 has no Unreal process.
class RunExperiments : Form
{
    class Choice
    {
        public string Value, Label;
        public override string ToString() { return Label; }
    }

    readonly string root = AppDomain.CurrentDomain.BaseDirectory.TrimEnd(Path.DirectorySeparatorChar);
    readonly TextBox log = new TextBox { Multiline=true, ReadOnly=true, ScrollBars=ScrollBars.Vertical, Dock=DockStyle.Fill, Font=new Font("Consolas",10) };
    readonly TextBox serverLog=new TextBox {Multiline=true,ReadOnly=true,ScrollBars=ScrollBars.Vertical,WordWrap=true,Dock=DockStyle.Fill,Font=new Font("Consolas",9)};
    readonly Label serverTitle=new Label {Text="llama.cpp 서버 로그 · 모델 로딩 대기",Dock=DockStyle.Top,Height=30,Padding=new Padding(6),AutoEllipsis=true};
    readonly Label status = new Label { Text="측정할 모델을 선택한 뒤 시작하세요.", Dock=DockStyle.Top, Height=90, Padding=new Padding(10) };
    readonly Button stop = new Button { Text="중지하고 결과 저장", Dock=DockStyle.Bottom, Height=40 };
    readonly ProgressBar progress=new ProgressBar {Dock=DockStyle.Top,Height=22,Minimum=0,Maximum=1000};
    readonly System.Windows.Forms.Timer timer=new System.Windows.Forms.Timer {Interval=1000};
    Process child;
    string batch;
    bool running;
    bool stopping;
    bool monitorOnly;
    bool exporting;
    bool postprocessing, postQueued, postRecover, postForce, reviewRunning;
    string postStopped, lastCompletedModels;
    readonly Label postStatus = new Label {Text="Excel 자동 생성 대기", Dock=DockStyle.Top, Height=34,
                                          Padding=new Padding(10,7,10,0), AutoEllipsis=true};
    readonly Button retry = new Button {Text="Excel 다시 시도", AutoSize=true, Visible=false};
    readonly Button mergeReview = new Button {Text="평가 합산 실행", AutoSize=true};
    readonly List<string> selectedModels = new List<string>();
    readonly Label selectionText = new Label {AutoSize=true, Padding=new Padding(3,8,3,0)};
    readonly Button chooseModels = new Button {Text="모델 선택", AutoSize=true};
    readonly Button start = new Button {Text="선택 모델 측정 시작", AutoSize=true};
    readonly Button chooseCalibration = new Button {Text="이전 상자 수 사용", AutoSize=true};
    readonly Button clearCalibration = new Button {Text="새로 보정", AutoSize=true};
    readonly Button export = new Button {Text="Excel 만들기 / 합치기", AutoSize=true};
    readonly FlowLayoutPanel actions = new FlowLayoutPanel {Dock=DockStyle.Top, Height=70, Padding=new Padding(6)};
    string calibrationSource;
    string monitorLog;
    readonly LiveLogTail serverTail=new LiveLogTail();
    readonly LiveLogTail progressTail=new LiveLogTail();
    string logPath;
    readonly object logLock = new object();

    static Dictionary<string,object> ReadJson(string path)
    {
        try {
            string text;
            using(var file=new FileStream(path,FileMode.Open,FileAccess.Read,FileShare.ReadWrite|FileShare.Delete))
            using(var reader=new StreamReader(file,Encoding.UTF8))
                text=reader.ReadToEnd();
            return new JavaScriptSerializer {MaxJsonLength=Int32.MaxValue}.Deserialize<Dictionary<string,object>>(text);
        } catch(IOException) {} catch(UnauthorizedAccessException) {} catch(ArgumentException) {} catch(InvalidOperationException) {}
        return null;
    }
    static string Value(Dictionary<string,object> data,string key)
    {
        object value; return data!=null && data.TryGetValue(key,out value) && value!=null ? value.ToString() : "";
    }
    List<Choice> RegisteredModels()
    {
        var choices=new List<Choice>();
        var registry=ReadJson(Path.Combine(root,"Config","BenchmarkModels.json"));
        object models;
        if(registry==null || !registry.TryGetValue("models",out models) || !(models is IEnumerable))
            return choices;
        foreach(object item in (IEnumerable)models) {
            var model=item as Dictionary<string,object>;
            if(model==null || Value(model,"enabled")=="False") continue;
            string id=Value(model,"id"), label=Value(model,"label");
            if(id.Length>0) choices.Add(new Choice {Value=id, Label=label.Length>0 ? label : id});
        }
        return choices;
    }
    Choice FinishedBatch(string directory)
    {
        var report=ReadJson(Path.Combine(directory,"summary.json"));
        string state=Value(report,"status");
        if(Value(report,"ended_utc").Length==0 || state=="Running" || state=="CalibratingWithoutLLM")
            return null;
        object models;
        var names=new List<string>();
        if(report.TryGetValue("models",out models) && models is IEnumerable)
            foreach(object item in (IEnumerable)models) names.Add(Value(item as Dictionary<string,object>,"label"));
        if(names.Count==0) return null;
        string badge=Value(report,"test_fixture")=="True" ? " · 가상 검사" : "";
        return new Choice {Value=directory,Label=Path.GetFileName(directory)+" · "+state+badge+" · "+String.Join(", ",names)};
    }
    List<Choice> FinishedBatches()
    {
        string folder=Path.Combine(root,"Saved","BenchmarkMatrices");
        var results=new List<Choice>();
        if(!Directory.Exists(folder)) return results;
        foreach(string path in Directory.GetDirectories(folder).OrderByDescending(x=>x,StringComparer.Ordinal)) {
            Choice choice=FinishedBatch(path);
            if(choice!=null) results.Add(choice);
        }
        return results;
    }
    List<string> Pick(string title,List<Choice> choices,IEnumerable<string> current,bool batches,bool single)
    {
        using(var dialog=new Form {Text=title,Width=930,Height=440,StartPosition=FormStartPosition.CenterParent,
                                  MinimizeBox=false,MaximizeBox=false}) {
            var list=new CheckedListBox {Dock=DockStyle.Fill,CheckOnClick=true,HorizontalScrollbar=true};
            foreach(Choice item in choices) list.Items.Add(item,current.Contains(item.Value));
            var buttons=new FlowLayoutPanel {Dock=DockStyle.Bottom,Height=47,Padding=new Padding(6)};
            var ok=new Button {Text="확인",AutoSize=true};
            var close=new Button {Text="취소",AutoSize=true,DialogResult=DialogResult.Cancel};
            ok.Click+=(s,e)=>{
                if(list.CheckedItems.Count==0 || (single && list.CheckedItems.Count!=1)) {
                    MessageBox.Show(dialog,single ? "실행 폴더 하나를 선택하세요." : "하나 이상 선택하세요.",title);
                    return;
                }
                dialog.DialogResult=DialogResult.OK;
            };
            if(!single) {
                var all=new Button {Text="전체 선택",AutoSize=true};
                var none=new Button {Text="선택 해제",AutoSize=true};
                all.Click+=(s,e)=>{for(int i=0;i<list.Items.Count;i++) list.SetItemChecked(i,true);};
                none.Click+=(s,e)=>{for(int i=0;i<list.Items.Count;i++) list.SetItemChecked(i,false);};
                buttons.Controls.Add(all); buttons.Controls.Add(none);
            }
            if(batches) {
                var add=new Button {Text="다른 실행 폴더 추가",AutoSize=true};
                add.Click+=(s,e)=>{
                    using(var browser=new FolderBrowserDialog {Description="summary.json이 있는 종료된 실행 폴더를 선택하세요.",ShowNewFolderButton=false}) {
                        if(browser.ShowDialog(dialog)!=DialogResult.OK) return;
                        Choice choice=FinishedBatch(browser.SelectedPath);
                        if(choice==null) {
                            MessageBox.Show(dialog,"종료된 실행의 원자료 폴더를 선택하세요.",title);
                            return;
                        }
                        foreach(Choice old in list.Items) if(String.Equals(old.Value,choice.Value,StringComparison.OrdinalIgnoreCase)) return;
                        list.Items.Add(choice,true);
                    }
                };
                buttons.Controls.Add(add);
            }
            buttons.Controls.Add(ok); buttons.Controls.Add(close);
            dialog.Controls.Add(list); dialog.Controls.Add(buttons);
            dialog.AcceptButton=ok; dialog.CancelButton=close;
            if(dialog.ShowDialog(this)!=DialogResult.OK) return null;
            return list.CheckedItems.Cast<Choice>().Select(item=>item.Value).ToList();
        }
    }
    void UpdateActions()
    {
        bool idle=!running && !exporting && !monitorOnly;
        chooseModels.Enabled=chooseCalibration.Enabled=export.Enabled=idle;
        clearCalibration.Enabled=idle && calibrationSource!=null;
        start.Enabled=idle && selectedModels.Count>0;
        if(!monitorOnly) stop.Enabled=running && !stopping;
        selectionText.Text=selectedModels.Count+"개 선택 · "+(calibrationSource==null ? "새 상자 보정" : "이전 상자 수");
    }
    async void BeginMeasurement()
    {
        if(running || exporting || selectedModels.Count==0) return;
        var arguments = new StringBuilder("--no-export");
        foreach(string id in selectedModels) arguments.Append(" --model ").Append(Quote(id));
        if(calibrationSource!=null) arguments.Append(" --reuse-calibration ").Append(Quote(calibrationSource));
        string selection=arguments.ToString();
        batch=null; lastCompletedModels=null; stopping=false; running=true;
        progress.Value=0; serverLog.Clear(); UpdateActions();
        try {
            status.Text="선택한 모델과 실행 파일을 확인합니다.";
            int code=await Task.Run(()=>RunChild("--check "+selection));
            if(code==0 && !stopping) {
                status.Text=selectedModels.Count+"개 모델 측정 중 · 모델당 16조건 × 100회";
                code=await Task.Run(()=>RunChild("--measured "+selection));
            }
            status.Text=stopping ? "중지했습니다. 원자료는 결과 폴더에서 확인하세요." : code==0
                ? "원자료 저장을 마쳤습니다. 결과 폴더에 Excel을 자동 생성합니다."
                : "확인이 필요한 항목이 있습니다. 로그와 원자료 폴더를 확인하세요.";
        } catch(Exception error) { Append(error.ToString()); status.Text="실행하지 못했습니다. 로그를 확인하세요."; }
        finally {
            running=false; UpdateActions();
            QueuePost(false, false, batch==null ? null : Path.GetFileName(batch));
        }
    }
    async void BeginExport()
    {
        if(running || exporting) return;
        var picked=Pick("Excel로 만들 실행 폴더 선택",FinishedBatches(),new string[0],true,false);
        if(picked==null) return;
        string arguments=String.Join(" ",picked.Select(Quote));
        exporting=true; UpdateActions();
        try {
            status.Text="저장된 원자료에서 Excel을 만드는 중입니다.";
            int code=await Task.Run(()=>RunChild(arguments,"export_only.py"));
            status.Text=code==0 ? "Excel을 저장했습니다. 결과 폴더를 열어 확인하세요."
                : "Excel 저장 중 문제가 발생했습니다. 로그를 확인하세요.";
        } catch(Exception error) { Append(error.ToString()); status.Text="Excel 저장에 실패했습니다. 로그를 확인하세요."; }
        finally { exporting=false; UpdateActions(); QueuePost(false, true); }
    }
    static void TailInto(LiveLogTail tail,string file,TextBox box)
    {
        bool reset; string text=tail.Read(file,out reset);
        if(reset) box.Clear();
        if(text.Length==0) return;
        bool atEnd=box.SelectionStart+box.SelectionLength>=box.TextLength;
        int selection=box.SelectionStart;
        box.AppendText(text);
        if(box.TextLength>220000) { box.Text=box.Text.Substring(box.TextLength-160000);atEnd=true; }
        if(atEnd) {box.SelectionStart=box.TextLength;box.ScrollToCaret();}
        else box.SelectionStart=Math.Min(selection,box.TextLength);
    }
    void RefreshLogs()
    {
        if(batch==null) return;
        var report=ReadJson(Path.Combine(batch,"summary.json"));
        if(monitorOnly && report!=null) {
            bool active=Value(report,"status")=="Running" || Value(report,"status")=="CalibratingWithoutLLM";
            stop.Enabled=active && !stopping;
            stop.Text=active ? (stopping ? "중지 요청 중" : "중지하고 결과 저장") : (Value(report,"status")=="Cancelled" ? "실험 중단됨" : "실험 종료됨");
        }
        if(monitorOnly && report!=null && Value(report,"status")!="Running" && Value(report,"status")!="CalibratingWithoutLLM") {
            string prefix=Value(report,"status")=="Cancelled" ? "중단된 실험 기록 · 이 창은 새 실험을 시작하지 않습니다.\n" : "종료된 실험 기록 · 이 창은 새 실험을 시작하지 않습니다.\n";
            if(!status.Text.StartsWith(prefix)) status.Text=prefix+status.Text;
        }
        object models;
        string selected=null,label=null;
        if(report!=null && report.TryGetValue("models",out models) && models is IEnumerable) {
            foreach(object item in (IEnumerable)models) {
                var model=item as Dictionary<string,object>; if(model==null) continue;
                string directory=Value(model,"directory"); if(directory.Length==0) continue;
                string candidate=Path.Combine(directory,"server.log");
                if(File.Exists(candidate)) {selected=candidate;label=Value(model,"label");}
                // Compatibility with older batches that owned a server per condition.
                object conditions;
                if(!File.Exists(candidate) && model.TryGetValue("conditions",out conditions) && conditions is IEnumerable)
                    foreach(object c in (IEnumerable)conditions) {
                        var condition=c as Dictionary<string,object>; if(condition==null) continue;
                        candidate=Value(condition,"server_log");
                        if(candidate.Length==0 && Value(condition,"directory").Length>0) candidate=Path.Combine(Value(condition,"directory"),"server.log");
                        if(File.Exists(candidate)) {selected=candidate;label=Value(model,"label");}
                    }
                if(selected!=null && Value(model,"status")=="Preparing") break;
            }
        }
        if(selected!=null) {
            serverTitle.Text="llama.cpp 서버 로그 · "+label;
            TailInto(serverTail,selected,serverLog);
        }
        if(monitorOnly) {
            if(monitorLog==null) {
                var files=Directory.GetFiles(Path.Combine(root,"Saved","Launcher"),"*.log");
                Array.Sort(files,StringComparer.Ordinal);Array.Reverse(files);
                foreach(string file in files) {
                    try {if(File.ReadAllText(file,Encoding.UTF8).Contains("MATRIX_DIRECTORY="+batch)) {monitorLog=file;break;}}
                    catch(IOException) {}
                }
            }
            if(monitorLog!=null) TailInto(progressTail,monitorLog,log);
        }
    }
    void Monitor(string directory)
    {
        monitorOnly=true;batch=Path.GetFullPath(directory);stop.Visible=true;
        actions.Visible=false;
        Text="벤치마크 진행 · llama.cpp 로그 보기";
        ReadProgress(Path.Combine(batch,"progress.json"));RefreshLogs();
    }

    static string Quote(string value) { return "\"" + value.Replace("\"", "\\\"") + "\""; }
    ProcessStartInfo Command(string arguments,string script)
    {
        var info = new ProcessStartInfo(Path.Combine(root,"Runtime","Python","python.exe"),
            "-X utf8 -u " + Quote(Path.Combine(root,"Tools",script)) +
            (script=="run_matrix.py" ? " --project-root " + Quote(root) : "") + " " + arguments);
        info.WorkingDirectory=root;
        info.UseShellExecute=false;
        info.CreateNoWindow=true;
        info.RedirectStandardOutput=true;
        info.RedirectStandardError=true;
        info.StandardOutputEncoding=Encoding.UTF8;
        info.StandardErrorEncoding=Encoding.UTF8;
        info.EnvironmentVariables["PYTHONIOENCODING"]="utf-8";
        return info;
    }
    void Append(string text)
    {
        if (text==null) return;
        lock(logLock) File.AppendAllText(logPath,text+Environment.NewLine,Encoding.UTF8);
        if(text.StartsWith("MATRIX_DIRECTORY=")) {
            batch=text.Substring("MATRIX_DIRECTORY=".Length);
            try {
                var process=child;
                if(process!=null) {
                    string folder=Path.Combine(root,"Saved","ResultsPostprocess","processes");
                    Directory.CreateDirectory(folder);
                    string marker=Path.Combine(folder,Path.GetFileName(batch)+".txt");
                    File.WriteAllText(marker,process.Id+" "+process.StartTime.ToUniversalTime().ToFileTimeUtc());
                }
            } catch(IOException) {} catch(UnauthorizedAccessException) {} catch(InvalidOperationException) {}
            catch(System.ComponentModel.Win32Exception) {}
            if(stopping) File.WriteAllText(Path.Combine(batch,"STOP"),"");
        }
        if(IsHandleCreated && !IsDisposed) BeginInvoke((Action)(()=>{
            log.AppendText(text+Environment.NewLine);
            if(log.TextLength>60000) log.Text=log.Text.Substring(log.TextLength-40000);
            log.SelectionStart=log.TextLength; log.ScrollToCaret();
        }));
    }
    int RunChild(string args,string script="run_matrix.py")
    {
        using(var p=new Process { StartInfo=Command(args,script) }) {
            child=p;
            p.OutputDataReceived+=(s,e)=>Append(e.Data);
            p.ErrorDataReceived+=(s,e)=>Append(e.Data);
            p.Start(); p.BeginOutputReadLine(); p.BeginErrorReadLine(); p.WaitForExit();
            int code=p.ExitCode; child=null; return code;
        }
    }
    void OpenResult(string name)
    {
        try {
            string folder=Path.Combine(root,"결과");
            Directory.CreateDirectory(folder);
            string target=name==null ? folder : Path.Combine(folder,name);
            if(name!=null && !File.Exists(target)) {
                MessageBox.Show(this,"Excel 자동 생성이 끝나면 지금 할 일.txt를 열 수 있습니다.","결과");
                return;
            }
            Process.Start(new ProcessStartInfo(target){UseShellExecute=true});
        } catch(Exception error) {postStatus.Text=error.Message;}
    }
    int RunPost(string arguments,string script,out string errorText)
    {
        var errors=new StringBuilder();
        using(var process=new Process {StartInfo=Command(arguments,script)}) {
            process.OutputDataReceived+=(s,e)=>Append(e.Data);
            process.ErrorDataReceived+=(s,e)=>{if(e.Data!=null) errors.AppendLine(e.Data); Append(e.Data);};
            process.Start();
            try { process.PriorityClass=ProcessPriorityClass.BelowNormal; }
            catch(System.ComponentModel.Win32Exception) {} catch(InvalidOperationException) {}
            process.BeginOutputReadLine(); process.BeginErrorReadLine(); process.WaitForExit();
            errorText=errors.ToString().Trim();
            return process.ExitCode;
        }
    }
    void WatchModelCompletion()
    {
        if(!running || batch==null) return;
        var report=ReadJson(Path.Combine(batch,"summary.json"));
        object models;
        if(report==null || !report.TryGetValue("models",out models) || !(models is IEnumerable)) return;
        string signature=String.Join("|",((IEnumerable)models).Cast<object>()
            .Select(item=>item as Dictionary<string,object>)
            .Where(item=>Value(item,"ended_utc").Length>0)
            .Select(item=>Value(item,"id")+":"+Value(item,"ended_utc")));
        if(signature.Length==0 || signature==lastCompletedModels) return;
        lastCompletedModels=signature;
        QueuePost(false,false);
    }
    async void QueuePost(bool recover,bool force,string stopped=null)
    {
        postQueued=true; postRecover|=recover; postForce|=force;
        if(stopped!=null) postStopped=stopped;
        if(postprocessing) return;
        postprocessing=true;
        try {
            while(postQueued && !IsDisposed) {
                string args=(postRecover?" --recover":"")+(postForce?" --force":"")
                    +(postStopped==null?"":" --stopped "+Quote(postStopped));
                postQueued=postRecover=postForce=false;postStopped=null;
                postStatus.Text="Excel 자동 생성 중";retry.Visible=false;
                string error="";
                try {
                    int code=await Task.Run(()=>RunPost(args,"postprocess_results.py",out error));
                    if(code==0) {postStatus.Text="Excel 자동 생성 완료";continue;}
                    if(error.Length==0) error="종료 코드 "+code;
                } catch(Exception failure) {error=failure.Message;}
                postStatus.Text="Excel 자동 생성 실패 · "+error;
                retry.Visible=true;
            }
        } finally {postprocessing=false;}
    }
    async void BeginReview()
    {
        if(reviewRunning) return;
        reviewRunning=true;mergeReview.Enabled=false;
        try {
            string error="";
            int code=await Task.Run(()=>RunPost("","merge_dialogue_review.py",out error));
            MessageBox.Show(this,code==0 ? "평가 합산 처리를 마쳤습니다. 결과 폴더와 지금 할 일.txt를 확인하세요."
                : "평가 합산 실패: "+error,"평가 합산");
        } catch(Exception error) {MessageBox.Show(this,error.Message,"평가 합산 실패");}
        finally {reviewRunning=false;mergeReview.Enabled=true;}
    }
    bool ReadProgress(string file)
    {
        try {
            var data=ReadJson(file);if(data==null) return false;
            status.Text=(stopping?"중지 요청 중 · ":"")+(string)data["display_text"];
            progress.Value=Math.Max(0,Math.Min(1000,(int)(Convert.ToDouble(data["percent"])*10)));
            return true;
        } catch(IOException) {} catch(ArgumentException) {} catch(InvalidOperationException) {}
        return false;
    }
    void RequestStop()
    {
        stopping=true;
        status.Text="중지 요청됨. 진행 중인 처리를 마치고 결과를 저장합니다.";
        stop.Enabled=false;
        if(batch!=null) File.WriteAllText(Path.Combine(batch,"STOP"),"");
    }
    RunExperiments(bool preview=false)
    {
        Text="로컬 LLM · 게임 부하 벤치마크"; Width=1500; Height=800;MinimumSize=new Size(1050,600);
        var split=new SplitContainer {Dock=DockStyle.Fill,Orientation=Orientation.Vertical,Size=new Size(1480,600),SplitterDistance=560};
        split.Panel1.Controls.Add(log);
        split.Panel1.Controls.Add(new Label {Text="벤치마크 진행 기록",Dock=DockStyle.Top,Height=30,Padding=new Padding(6)});
        split.Panel2.Controls.Add(serverLog);split.Panel2.Controls.Add(serverTitle);
        Controls.Add(split); Controls.Add(status); Controls.Add(progress); Controls.Add(postStatus); Controls.Add(stop);
        var results=new Button {Text="결과 폴더 열기",AutoSize=true};
        var todo=new Button {Text="지금 할 일 보기",AutoSize=true};
        actions.Controls.AddRange(new Control[]{chooseModels, start, chooseCalibration, clearCalibration,
            export, selectionText, results, todo, mergeReview, retry});
        results.Click+=(s,e)=>OpenResult(null);
        todo.Click+=(s,e)=>OpenResult("지금 할 일.txt");
        mergeReview.Click+=(s,e)=>BeginReview();
        retry.Click+=(s,e)=>QueuePost(!running,true);
        Controls.Add(actions);
        timer.Tick+=(s,e)=>{
            if((running || monitorOnly) && batch!=null) ReadProgress(Path.Combine(batch,"progress.json"));
            if(batch!=null) RefreshLogs();
            WatchModelCompletion();
        };
        timer.Start();
        Directory.CreateDirectory(Path.Combine(root,"Saved","Launcher"));
        logPath=Path.Combine(root,"Saved","Launcher",DateTime.UtcNow.ToString("yyyyMMddTHHmmss")+".log");
        stop.Click+=(s,e)=>RequestStop();
        FormClosing+=(s,e)=>{
            if(exporting) {e.Cancel=true; status.Text="Excel 저장이 끝나면 창을 닫을 수 있습니다.";}
            if(running && !monitorOnly){e.Cancel=true;RequestStop();}
        };
        Shown+=(s,e)=>{
            if(monitorOnly) RefreshLogs();
            else if(!preview) QueuePost(true,false);
            log.SelectionStart=log.TextLength;log.ScrollToCaret();
            serverLog.SelectionStart=serverLog.TextLength;serverLog.ScrollToCaret();
        };
        chooseModels.Click+=(s,e)=>{
            var choices=RegisteredModels();
            if(choices.Count==0) {status.Text="등록된 모델 설정을 읽지 못했습니다.";return;}
            var picked=Pick("측정할 모델 선택",choices,selectedModels,false,false);
            if(picked==null) return;
            selectedModels.Clear(); selectedModels.AddRange(picked); UpdateActions();
        };
        chooseCalibration.Click+=(s,e)=>{
            var picked=Pick("상자 수를 가져올 이전 실행 선택",FinishedBatches(),
                calibrationSource==null ? new string[0] : new[]{calibrationSource},true,true);
            if(picked==null) return;
            calibrationSource=picked[0]; UpdateActions();
            status.Text="상자 수 기준: "+Path.GetFileName(calibrationSource);
        };
        clearCalibration.Click+=(s,e)=>{calibrationSource=null;UpdateActions();status.Text="다음 실행에서 상자 수를 새로 보정합니다.";};
        start.Click+=(s,e)=>BeginMeasurement();
        export.Click+=(s,e)=>BeginExport();
        if(preview) actions.Visible=false;
        UpdateActions();
    }
    [STAThread]
    static int TailSelfTest(string directory)
    {
        Directory.CreateDirectory(directory);
        if(Directory.GetFileSystemEntries(directory).Length!=0) return 2;
        string a=Path.Combine(directory,"a.log"),b=Path.Combine(directory,"b.log");
        var encoding=new UTF8Encoding(false);bool reset;var tail=new LiveLogTail();
        File.WriteAllText(a,"start\n",encoding);
        if(tail.Read(a,out reset)!="start\n" || !reset || tail.Read(a,out reset)!="") return 3;
        byte[] korean=encoding.GetBytes("한");
        using(var file=new FileStream(a,FileMode.Append,FileAccess.Write,FileShare.ReadWrite)) file.Write(korean,0,1);
        if(tail.Read(a,out reset)!="") return 4;
        using(var file=new FileStream(a,FileMode.Append,FileAccess.Write,FileShare.ReadWrite)) file.Write(korean,1,korean.Length-1);
        if(tail.Read(a,out reset)!="한") return 5;
        File.WriteAllText(a,"new\n",encoding);
        if(tail.Read(a,out reset)!="new\n" || !reset) return 6;
        File.WriteAllText(b,"next\n",encoding);
        if(tail.Read(b,out reset)!="next\n" || !reset) return 7;
        string first=Path.Combine(directory,"A"),second=Path.Combine(directory,"B");
        Directory.CreateDirectory(first);Directory.CreateDirectory(second);
        File.WriteAllText(Path.Combine(first,"server.log"),"A\n",encoding);
        File.WriteAllText(Path.Combine(second,"server.log"),"B\n",encoding);
        var modelA=new Dictionary<string,object>{{"label","모델 A"},{"status","Preparing"},{"directory",first}};
        var modelB=new Dictionary<string,object>{{"label","모델 B"},{"status","Pending"},{"directory",second}};
        var report=new Dictionary<string,object>{{"models",new object[]{modelA,modelB}}};
        var serializer=new JavaScriptSerializer();
        using(var app=new RunExperiments(true)) {
            app.batch=directory;
            File.WriteAllText(Path.Combine(directory,"summary.json"),serializer.Serialize(report),encoding);
            app.RefreshLogs();if(app.serverLog.Text!="A\n") return 8;
            modelA["status"]="Finished";modelB["status"]="Preparing";
            File.WriteAllText(Path.Combine(directory,"summary.json"),serializer.Serialize(report),encoding);
            app.RefreshLogs();if(app.serverLog.Text!="B\n" || !app.serverTitle.Text.Contains("모델 B")) return 9;
        }
        File.WriteAllText(Path.Combine(directory,"verification.json"),"{\"passed\":true,\"incremental_read\":true,\"utf8_partial\":true,\"truncate\":true,\"model_switch\":true,\"no_benchmark_started\":true}",encoding);
        return 0;
    }
    [STAThread]
    static int Main(string[] args)
    {
        Application.EnableVisualStyles();
        if(args.Length==2 && args[0]=="--tail-selftest") return TailSelfTest(args[1]);
        bool monitor=args.Length==2 && args[0]=="--monitor";
        using(var app=new RunExperiments(args.Length>0)) {
            if(args.Length==3 && args[0]=="--progress-preview") {
                app.Monitor(Path.GetDirectoryName(Path.GetFullPath(args[1])));
                if(!app.ReadProgress(args[1])) return 2;
                app.ShowInTaskbar=false; app.StartPosition=FormStartPosition.Manual;
                app.Location=new Point(-30000,-30000); app.Show(); app.PerformLayout();
                Application.DoEvents();app.RefreshLogs();
                app.log.SelectionStart=app.log.TextLength;app.log.ScrollToCaret();
                app.serverLog.SelectionStart=app.serverLog.TextLength;app.serverLog.ScrollToCaret();
                Application.DoEvents();
                using(var bitmap=new Bitmap(app.Width,app.Height)) {
                    app.DrawToBitmap(bitmap,new Rectangle(0,0,app.Width,app.Height));
                    bitmap.Save(args[2],System.Drawing.Imaging.ImageFormat.Png);
                }
                return 0;
            }
            if(monitor) {app.Monitor(args[1]);Application.Run(app);return 0;}
            if(args.Length==1 && args[0]=="--check") return app.RunChild("--check --no-export");
            if(args.Length!=0) return 2;
            Application.Run(app); return 0;
        }
    }
}
