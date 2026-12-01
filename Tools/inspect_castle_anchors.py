import unreal,json,pathlib
unreal.get_editor_subsystem(unreal.LevelEditorSubsystem).load_level('/Game/DreamscapeSeries/DreamscapeCastle/Maps/DemoScene_Bundle_Relight')
out=[]
for a in unreal.get_editor_subsystem(unreal.EditorActorSubsystem).get_all_level_actors():
    label=a.get_actor_label()
    if any(word in label.lower() for word in ['water','lake','keep','castlebase','castle_base','castlemain','castle_main','church']):
        p=a.get_actor_location()
        out.append(dict(label=label,type=a.get_class().get_name(),position=[p.x,p.y,p.z],bounds=str(a.get_actor_bounds(False))))
pathlib.Path(unreal.Paths.project_dir(),'Saved/castle_anchors.json').write_text(json.dumps(out,indent=2))
