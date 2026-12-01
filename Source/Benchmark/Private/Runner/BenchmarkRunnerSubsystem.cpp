#include "Runner/BenchmarkRunnerSubsystem.h"
#include "BenchmarkConfigData.h"
#include "LLM/BenchmarkLLMClientSubsystem.h"
#include "LLM/BenchmarkDialogueProtocol.h"
#include "Results/BenchmarkResultWriter.h"
#include "Engine/World.h"

UBenchmarkRunnerSubsystem::UBenchmarkRunnerSubsystem() = default;
UBenchmarkRunnerSubsystem::~UBenchmarkRunnerSubsystem() = default;
void UBenchmarkRunnerSubsystem::Initialize(FSubsystemCollectionBase &Collection)
{
    Super::Initialize(Collection);
    Client = Collection.InitializeDependency<UBenchmarkLLMClientSubsystem>();
    TickHandle = FTSTicker::GetCoreTicker().AddTicker(
        FTickerDelegate::CreateUObject(this, &UBenchmarkRunnerSubsystem::Tick));
}
void UBenchmarkRunnerSubsystem::Deinitialize()
{
    CancelRun();
    FTSTicker::GetCoreTicker().RemoveTicker(TickHandle);
    Client = nullptr;
    Super::Deinitialize();
}
FString UBenchmarkRunnerSubsystem::GetOutputDirectory() const
{
    return Writer ? Writer->Directory : TEXT("");
}
void UBenchmarkRunnerSubsystem::Change(EStep NewStep, const FString &Message)
{
    Step = NewStep;
    StateAt = FPlatformTime::Seconds();
    OnStatus.Broadcast(Message);
}
bool UBenchmarkRunnerSubsystem::Start(const FBenchmarkSettings &S, bool RequiresPresentation)
{
    if (bRunning)
        return false;
    FString Error;
    if (!UBenchmarkConfigData::Validate(S, Error))
    {
        OnStatus.Broadcast(Error);
        return false;
    }
    Config = S;
    bRequiresUI = RequiresPresentation;
    Tasks.Reset();
    Attempts.Reset();
    TaskIndex = 0;
    bHasRequest = false;
    bRetry = false;
    bAllSucceeded = true;
    bSpeedGateEvaluated = false;
    bSpeedProbeFailed = false;
    SpeedSamples.Reset();
    Tasks = UBenchmarkConfigData::BuildTasks(Config);
    Writer = MakeShared<FBenchmarkResultWriter>();
    if (!Writer->Begin(Config, Tasks, GetWorld() ? GetWorld()->GetMapName() : TEXT("Unknown"),
                       RequiresPresentation))
    {
        OnStatus.Broadcast(Writer->LastError);
        return false;
    }
    ++RunGeneration;
    bRunning = true;
    bProbePending = false;
    NextProbeAt = 0;
    Change(Config.bUseMock ? EStep::Cooldown : EStep::Ready, TEXT("Run started: ") + Writer->Directory);
    return true;
}
void UBenchmarkRunnerSubsystem::BeginTask()
{
    if (TaskIndex >= Tasks.Num())
    {
        Finish(bAllSucceeded, TEXT("Completed"));
        return;
    }
    const auto &Task = Tasks[TaskIndex];
    if (Config.bEnableSpeedGate && !bSpeedGateEvaluated && !Task.bWarmup && !Task.bSpeedProbe &&
        !EvaluateSpeedGate())
        return;
    Current = FBenchmarkRequestResult();
    Attempts.Reset();
    Current.RequestID = FGuid::NewGuid().ToString(EGuidFormats::Digits);
    Current.CaseID = Task.Case.CaseID;
    Current.Phase = Task.Phase;
    Current.RepeatIndex = Task.RepeatIndex;
    Current.bWarmup = Task.bWarmup;
    Current.bSpeedProbe = Task.bSpeedProbe;
    Current.RequestedSeed = Task.RequestedSeed;
    Current.StartedAt = FPlatformTime::Seconds();
    Current.bRequiresPresentation = bRequiresUI;
    Current.InteractionAt = bRequiresUI ? Current.StartedAt : -1;
    bHasRequest = true;
    bRetry = false;
    SendAttempt();
}
void UBenchmarkRunnerSubsystem::SendAttempt()
{
    if (!bRunning || !bHasRequest)
        return;
    ActivePayload = FBenchmarkDialogueProtocol::BuildPayload(Tasks[TaskIndex].Case, Config,
        Current.RequestedSeed + Current.AttemptCount * Config.RetrySeedOffset);
    AttemptAt = FPlatformTime::Seconds();
    ++Current.AttemptCount;
    Change(Config.bUseMock ? EStep::Mock : EStep::Attempt,
           FString::Printf(TEXT("%d / %d | %s | %s | attempt %d"), TaskIndex + 1, Tasks.Num(),
                           Current.bWarmup ? TEXT("Warmup") : *Current.Phase, *Current.CaseID,
                           Current.AttemptCount));
    if (Config.bUseMock)
        return;
    const uint64 Generation = RunGeneration;
    const FString ID = Current.RequestID;
    TWeakObjectPtr<UBenchmarkRunnerSubsystem> Weak(this);
    Client->Send(ID, Current.AttemptCount - 1, ActivePayload, Config,
                 [Weak, Generation, ID](FBenchmarkAttemptResult R) {
                     auto *Self = Weak.Get();
                     if (Self && Self->bRunning && Self->RunGeneration == Generation && Self->bHasRequest &&
                         Self->Current.RequestID == ID && Self->Step == EStep::Attempt)
                         Self->AttemptCompleted(MoveTemp(R));
                 });
}
void UBenchmarkRunnerSubsystem::AttemptCompleted(FBenchmarkAttemptResult R)
{
    FString Dialogue;
    if (!R.bTransportSuccess && FPlatformTime::Seconds() - AttemptAt >= Config.AttemptTimeoutSeconds)
        R.Error = TEXT("AttemptTimeout");
    const bool Success = FBenchmarkDialogueProtocol::Parse(R, Tasks[TaskIndex].Case, Dialogue);
    const FString Error = R.Error;
    R.RequestedSeed = Current.RequestedSeed + R.AttemptIndex * Config.RetrySeedOffset;
    Attempts.Add(MoveTemp(R));
    if (Success)
    {
        Current.Dialogue = Dialogue;
        Current.ValidatedAt = FPlatformTime::Seconds();
        Current.Status = TEXT("Succeeded");
        Current.Source = Config.bUseMock
                             ? TEXT("Mock")
                             : (Current.AttemptCount == 1 ? TEXT("LLMFirstAttempt") : TEXT("LLMAfterRetry"));
        Current.bLLMSucceeded = !Config.bUseMock;
        Present();
        return;
    }
    if (Current.AttemptCount <= Config.MaxRetries &&
        FPlatformTime::Seconds() - Current.StartedAt < Config.RequestTimeoutSeconds)
    {
        bRetry = true;
        NextProbeAt = 0;
        Change(Config.bUseMock ? EStep::Cooldown : EStep::Idle, TEXT("Retry: waiting for idle server"));
    }
    else
        FailRequest(Error);
}
void UBenchmarkRunnerSubsystem::Timeout(const FString &Reason)
{
    if (Step == EStep::Attempt || Step == EStep::Mock)
    {
        FBenchmarkAttemptResult R = Client->CancelWithResult(Reason);
        R.RequestID = Current.RequestID;
        R.AttemptIndex = Current.AttemptCount - 1;
        R.Payload = ActivePayload;
        R.SentAt = AttemptAt;
        R.EndedAt = FPlatformTime::Seconds();
        R.Error = Reason;
        R.RequestedSeed = Current.RequestedSeed + R.AttemptIndex * Config.RetrySeedOffset;
        Attempts.Add(MoveTemp(R));
    }
    else
        Client->Cancel();
    bProbePending = false;
    FailRequest(Reason);
}
void UBenchmarkRunnerSubsystem::FailRequest(const FString &Reason)
{
    Current.Error = Reason;
    Current.Status = Reason.Contains(TEXT("Timeout")) ? TEXT("TimedOut") : TEXT("Failed");
    bAllSucceeded = false;
    if (Config.bUseFallback)
    {
        Current.Source = TEXT("Fallback");
        Current.Dialogue = FBenchmarkDialogueProtocol::Fallback(Tasks[TaskIndex].Case);
        Current.ValidatedAt = FPlatformTime::Seconds();
        Present();
    }
    else
        SaveCurrent();
}
void UBenchmarkRunnerSubsystem::Present()
{
    Change(EStep::Presenting, TEXT("Dialogue ready: ") + Current.Source);
    if (!bRequiresUI)
    {
        SaveCurrent();
        return;
    }
    OnDialogue.Broadcast(Current.RequestID, Current.Dialogue);
}
void UBenchmarkRunnerSubsystem::NotifyPresented(const FString &ID, double At)
{
    if (bRunning && bHasRequest && Step == EStep::Presenting && ID == Current.RequestID &&
        At >= Current.ValidatedAt)
    {
        Current.PresentedAt = At;
        Current.bPresented = true;
        SaveCurrent();
    }
}
void UBenchmarkRunnerSubsystem::SaveCurrent()
{
    if (!bHasRequest)
        return;
    bHasRequest = false;
    Current.EndedAt = FPlatformTime::Seconds();
    for (const auto &A : Attempts)
        if (!Writer->Attempt(A))
        {
            Finish(false, Writer->LastError);
            return;
        }
    if (!Writer->Request(Current))
    {
        Finish(false, Writer->LastError);
        return;
    }
    // First-attempt server timing only: retries and fallback must not improve eligibility.
    if (Current.bSpeedProbe)
    {
        if (Attempts.IsEmpty() || !Attempts[0].bProtocolValid || !Current.bLLMSucceeded)
            bSpeedProbeFailed = true;
        else
        {
            const auto &A = Attempts[0];
            const double TPS =
                A.PredictedTokens > 0 && A.PredictedMs > 0 ? A.PredictedTokens * 1000.0 / A.PredictedMs : -1;
            if (FMath::IsFinite(TPS) && TPS > 0)
                SpeedSamples.Add(TPS);
        }
    }
    ++TaskIndex;
    bRetry = false;
    NextProbeAt = 0;
    Change(Config.bUseMock ? EStep::Cooldown : EStep::Idle,
           TEXT("Saved: ") + Current.Status + TEXT(" / ") + Current.Source);
}
bool UBenchmarkRunnerSubsystem::EvaluateSpeedGate()
{
    bSpeedGateEvaluated = true;
    double Median = -1;
    FString Decision;
    if (bSpeedProbeFailed)
        Decision = TEXT("PreflightFailed");
    else if (SpeedSamples.Num() != Config.SpeedProbeCount)
        Decision = TEXT("PreflightMetricsUnavailable");
    else
    {
        TArray<double> Sorted = SpeedSamples;
        Sorted.Sort();
        const int32 Middle = Sorted.Num() / 2;
        Median = Sorted.Num() % 2 ? Sorted[Middle] : (Sorted[Middle - 1] + Sorted[Middle]) / 2.0;
        Decision = Median < Config.MinTokensPerSecond ? TEXT("SkippedLowTPS") : TEXT("Passed");
    }
    if (!Writer->SpeedGate(Decision, SpeedSamples, Median, Config.MinTokensPerSecond, Config.SpeedProbeCount,
                           Tasks.Num() - TaskIndex))
    {
        Finish(false, Writer->LastError);
        return false;
    }
    if (Decision == TEXT("Passed"))
        return true;
    for (int32 I = TaskIndex; I < Tasks.Num(); ++I)
        if (!Writer->SkippedTask(Tasks[I], I, Decision))
        {
            Finish(false, Writer->LastError);
            return false;
        }
    Finish(false,
           FString::Printf(TEXT("%s; probe median TPS=%s; threshold=%.2f; main requests not sent=%d"),
                           *Decision, Median >= 0 ? *FString::SanitizeFloat(Median) : TEXT("unavailable"),
                           Config.MinTokensPerSecond, Tasks.Num() - TaskIndex));
    return false;
}
void UBenchmarkRunnerSubsystem::Finish(bool Success, const FString &Reason)
{
    if (!bRunning)
        return;
    bRunning = false;
    ++RunGeneration;
    bProbePending = false;
    Client->Cancel();
    Step = EStep::Stopped;
    if (Writer &&
        !Writer->Event(TEXT("RunFinished"), FString::Printf(TEXT("success=%d; %s"), Success, *Reason)))
        Success = false;
    OnStatus.Broadcast((Success ? TEXT("Finished: ") : TEXT("Stopped / failures: ")) + Reason + TEXT("\n") +
                       GetOutputDirectory());
    UE_LOG(LogTemp, Display, TEXT("BENCHMARK_RUN_FINISHED success=%d reason=%s output=%s"), Success, *Reason,
           *GetOutputDirectory());
    OnFinished.Broadcast(Success, GetOutputDirectory());
}
void UBenchmarkRunnerSubsystem::CancelRun()
{
    if (!bRunning)
        return;
    bProbePending = false;
    if (bHasRequest)
    {
        if (Step == EStep::Attempt || Step == EStep::Mock)
        {
            FBenchmarkAttemptResult R = Client->CancelWithResult(TEXT("Cancelled"));
            R.RequestID = Current.RequestID;
            R.AttemptIndex = Current.AttemptCount - 1;
            R.Payload = ActivePayload;
            R.SentAt = AttemptAt;
            R.EndedAt = FPlatformTime::Seconds();
            R.Error = TEXT("Cancelled");
            R.RequestedSeed = Current.RequestedSeed + R.AttemptIndex * Config.RetrySeedOffset;
            Attempts.Add(MoveTemp(R));
        }
        Current.Status = TEXT("Cancelled");
        Current.Error = TEXT("Cancelled");
        SaveCurrent();
    }
    Finish(false, TEXT("Cancelled; server idle must be verified before the next run"));
}
bool UBenchmarkRunnerSubsystem::WriteFrames(const FString &CSV)
{
    if (!Writer)
        return false;
    if (!Writer->Frames(CSV))
    {
        if (bRunning)
            CancelRun();
        return false;
    }
    return true;
}
bool UBenchmarkRunnerSubsystem::Tick(float)
{
    if (!bRunning)
        return true;
    const double Now = FPlatformTime::Seconds();
    if (bHasRequest && Step != EStep::Presenting && Now - Current.StartedAt >= Config.RequestTimeoutSeconds)
    {
        Timeout(TEXT("RequestTimeout"));
        return true;
    }
    if (Step == EStep::Attempt && Now - AttemptAt >= Config.AttemptTimeoutSeconds)
    {
        Timeout(TEXT("AttemptTimeout"));
        return true;
    }
    if (Step == EStep::Presenting && Now - StateAt >= Config.UIAcknowledgementTimeoutSeconds)
    {
        Current.Status = TEXT("Failed");
        Current.Error = TEXT("PresentationUnavailable");
        bAllSucceeded = false;
        SaveCurrent();
        return true;
    }
    if (Step == EStep::Mock && Now - StateAt >= Config.MockDelaySeconds)
    {
        auto J = MakeShared<FJsonObject>();
        const auto &C = Tasks[TaskIndex].Case;
        J->SetStringField(TEXT("quest_text"), FBenchmarkDialogueProtocol::Fallback(C));
        J->SetStringField(TEXT("quest_type"),
                          C.QuestType == EBenchmarkQuestType::Fetch ? TEXT("fetch") : TEXT("sell"));
        J->SetStringField(TEXT("target_item_id"), C.ItemID);
        J->SetNumberField(TEXT("target_amount"), C.TargetAmount);
        FBenchmarkAttemptResult R;
        R.RequestID = Current.RequestID;
        R.AttemptIndex = Current.AttemptCount - 1;
        R.Payload = ActivePayload;
        R.SentAt = AttemptAt;
        R.EndedAt = Now;
        R.Content = FBenchmarkDialogueProtocol::Serialize(J);
        R.RawResponse = R.Content;
        R.HttpStatus = 200;
        R.bTransportSuccess = true;
        R.FinishReason = TEXT("stop");
        AttemptCompleted(MoveTemp(R));
        return true;
    }
    if (Step == EStep::Cooldown && Now - StateAt >= Config.CooldownSeconds)
    {
        if (bRetry)
        {
            bRetry = false;
            SendAttempt();
        }
        else
            BeginTask();
        return true;
    }
    if (Step == EStep::Ready || Step == EStep::Idle)
    {
        if (Now - StateAt >= Config.IdleTimeoutSeconds)
        {
            if (bHasRequest)
            {
                Client->Cancel();
                bProbePending = false;
                Current.Status = TEXT("Failed");
                Current.Error = TEXT("ServerIdleTimeout");
                SaveCurrent();
            }
            Finish(false, TEXT("Server readiness/idle unverified: ") + LastProbeError);
            return true;
        }
        if (!bProbePending && Now >= NextProbeAt)
        {
            bProbePending = true;
            const bool Idle = Step == EStep::Idle;
            const uint64 Generation = RunGeneration;
            TWeakObjectPtr<UBenchmarkRunnerSubsystem> Weak(this);
            Client->Probe(Idle ? Config.SlotsURL : Config.HealthURL, Idle,
                          [Weak, Generation, Idle](bool OK, FString Error) {
                              auto *Self = Weak.Get();
                              if (!Self || !Self->bRunning || Self->RunGeneration != Generation)
                                  return;
                              Self->bProbePending = false;
                              Self->LastProbeError = Error;
                              Self->NextProbeAt = FPlatformTime::Seconds() + 0.5;
                              if (OK)
                                  Self->Change(Idle ? EStep::Cooldown : EStep::Idle,
                                               Idle ? TEXT("Server idle; cooldown")
                                                    : TEXT("Server ready; checking all slots"));
                          });
        }
    }
    return true;
}
