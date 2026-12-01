#include "World/BenchmarkGameMode.h"
#include "World/BenchmarkController.h"
#include "EngineUtils.h"
ABenchmarkGameMode::ABenchmarkGameMode()
{
    DefaultPawnClass = nullptr;
}
void ABenchmarkGameMode::BeginPlay()
{
    Super::BeginPlay();
    for (TActorIterator<ABenchmarkController> It(GetWorld()); It; ++It)
        return;
    GetWorld()->SpawnActor<ABenchmarkController>();
}
