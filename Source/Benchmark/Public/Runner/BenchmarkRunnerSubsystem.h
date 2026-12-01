#pragma once
#include "CoreMinimal.h"
#include "Subsystems/GameInstanceSubsystem.h"
#include "Containers/Ticker.h"
#include "BenchmarkTypes.h"
#include "BenchmarkRunnerSubsystem.generated.h"

class FBenchmarkResultWriter;
class UBenchmarkLLMClientSubsystem;
DECLARE_MULTICAST_DELEGATE_OneParam(FBenchmarkStatusEvent, const FString &);
DECLARE_MULTICAST_DELEGATE_TwoParams(FBenchmarkDialogueEvent, const FString &, const FString &);
DECLARE_MULTICAST_DELEGATE_TwoParams(FBenchmarkFinishedEvent, bool, const FString &);

UCLASS()
class BENCHMARK_API UBenchmarkRunnerSubsystem : public UGameInstanceSubsystem
{
    GENERATED_BODY()
  public:
    UBenchmarkRunnerSubsystem();
    virtual ~UBenchmarkRunnerSubsystem() override;
    virtual void Initialize(FSubsystemCollectionBase &Collection) override;
    virtual void Deinitialize() override;
    bool Start(const FBenchmarkSettings &Settings, bool RequiresPresentation = true);
    void CancelRun();
    void NotifyPresented(const FString &RequestID, double At);
    bool IsRunning() const
    {
        return bRunning;
    }
    FString GetOutputDirectory() const;
    FString GetRequestID() const
    {
        return bHasRequest ? Current.RequestID : TEXT("");
    }
    FString GetPhase() const
    {
        return bHasRequest ? Current.Phase : TEXT("BetweenRequests");
    }
    bool WriteFrames(const FString &CSV);
    FBenchmarkStatusEvent OnStatus;
    FBenchmarkDialogueEvent OnDialogue;
    FBenchmarkFinishedEvent OnFinished;

  private:
    enum class EStep
    {
        Stopped,
        Ready,
        Idle,
        Cooldown,
        Attempt,
        Mock,
        Presenting
    };
    EStep Step = EStep::Stopped;
    UPROPERTY() TObjectPtr<UBenchmarkLLMClientSubsystem> Client;
    FBenchmarkSettings Config;
    TArray<FBenchmarkTask> Tasks;
    TArray<FBenchmarkAttemptResult> Attempts;
    TArray<double> SpeedSamples;
    FBenchmarkRequestResult Current;
    TSharedPtr<FBenchmarkResultWriter> Writer;
    FTSTicker::FDelegateHandle TickHandle;
    int32 TaskIndex = 0;
    bool bRunning = false, bHasRequest = false, bRequiresUI = true, bProbePending = false, bRetry = false,
         bAllSucceeded = true;
    bool bSpeedGateEvaluated = false, bSpeedProbeFailed = false;
    uint64 RunGeneration = 0;
    double StateAt = 0, NextProbeAt = 0, AttemptAt = 0;
    FString ActivePayload, LastProbeError;
    bool Tick(float Delta);
    void Change(EStep NewStep, const FString &Message);
    void BeginTask();
    void SendAttempt();
    void AttemptCompleted(FBenchmarkAttemptResult Result);
    void Timeout(const FString &Reason);
    void FailRequest(const FString &Reason);
    void Present();
    void SaveCurrent();
    bool EvaluateSpeedGate();
    void Finish(bool Success, const FString &Reason);
};
