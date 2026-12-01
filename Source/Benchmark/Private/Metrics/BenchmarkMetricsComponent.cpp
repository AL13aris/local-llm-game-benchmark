#include "Metrics/BenchmarkMetricsComponent.h"
#include "Runner/BenchmarkRunnerSubsystem.h"
UBenchmarkMetricsComponent::UBenchmarkMetricsComponent()
{
    PrimaryComponentTick.bCanEverTick = true;
}
void UBenchmarkMetricsComponent::AttachRunner(UBenchmarkRunnerSubsystem *Value)
{
    Runner = Value;
}
void UBenchmarkMetricsComponent::Flush()
{
    if (Runner && !Buffer.IsEmpty())
        Runner->WriteFrames(Buffer);
    Buffer.Reset();
    Samples = 0;
}
void UBenchmarkMetricsComponent::EndPlay(const EEndPlayReason::Type Reason)
{
    Flush();
    Super::EndPlay(Reason);
}
void UBenchmarkMetricsComponent::TickComponent(float Delta, ELevelTick Type, FActorComponentTickFunction *TF)
{
    Super::TickComponent(Delta, Type, TF);
    if (!Runner || !Runner->IsRunning())
    {
        Previous = -1;
        return;
    }
    if (Directory != Runner->GetOutputDirectory())
    {
        Directory = Runner->GetOutputDirectory();
        Buffer = TEXT("monotonic_s,actor_tick_interval_s,world_delta_s,request_id,phase\n");
        Samples = 0;
        Previous = -1;
    }
    const double Now = FPlatformTime::Seconds();
    if (Previous >= 0)
        Buffer += FString::Printf(TEXT("%.9f,%.9f,%.9f,%s,%s\n"), Now, Now - Previous, double(Delta),
                                  *Runner->GetRequestID(), *Runner->GetPhase());
    Previous = Now;
    // 장시간 실행에서도 메모리를 제한한다. 이 주기적 기록 비용은 별도로 고려한다.
    if (++Samples >= 10000)
        Flush();
}
