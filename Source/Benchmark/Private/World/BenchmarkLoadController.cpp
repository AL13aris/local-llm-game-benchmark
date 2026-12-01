#include "World/BenchmarkLoadController.h"
#include "Engine/StaticMeshActor.h"
#include "Components/StaticMeshComponent.h"
#include "Engine/World.h"
void ABenchmarkLoadController::BeginPlay()
{
    Super::BeginPlay();
    RebuildLoad();
}
void ABenchmarkLoadController::RebuildLoad()
{
    for (const auto &A : Spawned)
        if (IsValid(A.Get()))
            A->Destroy();
    Spawned.Reset();
    UStaticMesh *Mesh = LoadObject<UStaticMesh>(nullptr, TEXT("/Engine/BasicShapes/Cube.Cube"));
    if (!Mesh || !GetWorld())
        return;
    const int32 Count = FMath::Clamp(ActorCount, 0, 10000);
    const int32 Width = FMath::Max(1, FMath::CeilToInt(FMath::Sqrt(float(Count))));
    for (int32 I = 0; I < Count; ++I)
    {
        auto *A = GetWorld()->SpawnActor<AStaticMeshActor>(
            GetActorLocation() + FVector((I / Width) * Spacing, ((I % Width) - Width / 2) * Spacing, 50),
            FRotator::ZeroRotator);
        if (A)
        {
            auto *C = A->GetStaticMeshComponent();
            C->SetMobility(EComponentMobility::Movable);
            C->SetStaticMesh(Mesh);
            C->SetCollisionEnabled(ECollisionEnabled::NoCollision);
            A->SetActorTickEnabled(false);
            Spawned.Add(A);
        }
    }
    UE_LOG(LogTemp, Display,
           TEXT("BENCHMARK_LOAD requested=%d actual=%d spacing=%.1f collision=off actor_tick=off"), Count,
           Spawned.Num(), Spacing);
}
void ABenchmarkLoadController::EndPlay(const EEndPlayReason::Type Reason)
{
    for (const auto &A : Spawned)
        if (IsValid(A.Get()))
            A->Destroy();
    Spawned.Reset();
    Super::EndPlay(Reason);
}
