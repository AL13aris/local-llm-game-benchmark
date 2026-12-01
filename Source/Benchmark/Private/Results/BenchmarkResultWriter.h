#pragma once
#include "CoreMinimal.h"
#include "BenchmarkTypes.h"
#include "Dom/JsonObject.h"

class FBenchmarkResultWriter
{
  public:
    FString RunID, Directory, LastError;
    bool Begin(const FBenchmarkSettings &Settings, const TArray<FBenchmarkTask> &Tasks, const FString &Map,
               bool RequiresPresentation);
    bool Attempt(const FBenchmarkAttemptResult &Result);
    bool Request(const FBenchmarkRequestResult &Result);
    bool Event(const FString &Name, const FString &Detail);
    bool Frames(const FString &CSV);
    bool SpeedGate(const FString &Decision, const TArray<double> &Samples, double Median, double Threshold,
                   int32 ExpectedSamples, int32 MainRequestCount);
    bool SkippedTask(const FBenchmarkTask &Task, int32 Index, const FString &Reason);

  private:
    bool Save(const FString &Name, const FString &Text, bool Append = false);
    bool Row(const FString &Name, const TSharedRef<FJsonObject> &Json);
};
