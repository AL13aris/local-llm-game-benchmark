"""Resolve editor development versus packaged game commands without machine paths."""
import pathlib
import run_all_models as base


def packaged_executable(root):
    config = root / 'Config/PackagedRuntime.json'
    if not config.is_file():
        return None
    return base.inside(root, base.read_json(config)['gameExecutable'])


def game_command(args, root, map_name):
    executable = packaged_executable(root)
    if executable is not None:
        if not executable.is_file():
            raise FileNotFoundError('Packaged game missing: ' + str(executable))
        return [str(executable), map_name]
    return [str(pathlib.Path(args.engine_root) / 'Engine/Binaries/Win64/UnrealEditor.exe'),
            str(root / 'Benchmark.uproject'), map_name, '-game']


def module_path(root):
    return packaged_executable(root) or root / 'Binaries/Win64/UnrealEditor-Benchmark.dll'


def export_command(args, root):
    if packaged_executable(root) is not None:
        return game_command(args, root, '/Engine/Maps/Entry?game=/Script/Benchmark.BenchmarkGameMode') + ['-BenchmarkExportOnly']
    return [str(pathlib.Path(args.engine_root) / 'Engine/Binaries/Win64/UnrealEditor-Cmd.exe'),
            str(root / 'Benchmark.uproject'), '-run=BenchmarkExport']
