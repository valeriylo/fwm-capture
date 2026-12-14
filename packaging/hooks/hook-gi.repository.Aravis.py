from PyInstaller.utils.hooks.gi import GiModuleInfo

module_info = GiModuleInfo("Aravis", "0.8")
if not module_info.available:
    raise RuntimeError("Aravis 0.8 and its GIR/typelib files are required to build CSBS")
binaries, datas, hiddenimports = module_info.collect_typelib_data()
