#pragma once
#include "CoreMinimal.h"
#include "Subsystems/GameInstanceSubsystem.h"
#include "Interfaces/IHttpRequest.h"
#include "BenchmarkTypes.h"
#include "BenchmarkLLMClientSubsystem.generated.h"

UCLASS()
class BENCHMARK_API UBenchmarkLLMClientSubsystem : public UGameInstanceSubsystem
{
    GENERATED_BODY()
  public:
    virtual void Deinitialize() override;
    void Send(const FString &RequestID, int32 AttemptIndex, const FString &Payload,
              const FBenchmarkSettings &Settings, TFunction<void(FBenchmarkAttemptResult)> Complete);
    void Probe(const FString &URL, bool RequireIdle, TFunction<void(bool, FString)> Complete);
    void Cancel();
    FBenchmarkAttemptResult CancelWithResult(const FString &Reason);

  private:
    TSharedPtr<IHttpRequest, ESPMode::ThreadSafe> Active, ProbeRequest;
    uint64 Generation = 0, ProbeGeneration = 0;
    TFunction<FBenchmarkAttemptResult()> Snapshot;
};
