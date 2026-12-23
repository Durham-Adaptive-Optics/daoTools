#! /usr/bin/env python
# encoding: utf-8
# Sylvain Cetre
import os
import glob
# the following two variables are used by the target "waf dist"
VERSION='0.0.1'
APPNAME='daoTools'

# if you want to cross-compile, use a different command line:
# CC=mingw-gcc AR=mingw-ar waf configure build

top = '.'

from waflib import Configure, Logs, Utils, Context, Task, TaskGen
from waflib.Tools import c_preproc
#Configure.autoconfig = True # True/False/'clobber'

# CUDA sources (.cu) compiled by nvcc (same as waf's optional extras/cuda.py);
# flags in env.CUDAFLAGS, set where the GPU library is built (src/wscript_build).
class cuda(Task.Task):
	run_str = '${NVCC} ${CUDAFLAGS} ${CPPPATH_ST:INCPATHS} ${DEFINES_ST:DEFINES} -c ${SRC} -o ${TGT}'
	color = 'GREEN'
	ext_in = ['.h']
	vars = ['CCDEPS']
	scan = c_preproc.scan
	shell = False

@TaskGen.extension('.cu')
def cuda_hook(self, node):
	return self.create_compiled_task('cuda', node)

def options(opt):
	opt.load('compiler_c compiler_cxx gnu_dirs')
	opt.add_option('--without-rust', dest='without_rust', default=False, action='store_true',
	               help='do not build the Rust tools (daoShmTui, daoShmViewerGpui, daoShmViewerEgui) even when cargo is found')
	opt.add_option('--without-gpui', dest='without_gpui', default=False, action='store_true',
	               help='do not build daoShmViewerGpui (GPUI) even when its toolchain is found')
	opt.add_option('--without-egui', dest='without_egui', default=False, action='store_true',
	               help='do not build daoShmViewerEgui (egui) even when its toolchain is found')

def configure(conf):
	conf.load('compiler_c compiler_cxx gnu_dirs')
	conf.write_config_header('config.h')
	print('→ prefix is ' + conf.options.prefix)

	# -march=native, only if its code runs here: some VMs (UTM on Apple silicon)
	# advertise SVE but fault on it (SIGILL).
	conf.env.MARCH_NATIVE = ['-march=native'] if conf.check_cc(
		fragment="""#ifdef __ARM_FEATURE_SVE
#include <arm_sve.h>
int main(void) { return svcntw() == 0; }
#else
int main(void) { return 0; }
#endif""",
		cflags=['-march=native'], execute=True, mandatory=False,
		msg='Checking that -march=native code runs') else []

	# Optional C++ application dependencies must not block the core C tools.
	for package, uselib in (
		('protobuf', 'PROTOBUF'),
		('cfitsio', 'cfitsio'),
		('yaml-cpp', 'YAMLCPP'),
		('fmt', 'FMT'),
		('libzmq', 'ZMQ'),
	):
		conf.env[uselib.upper() + '_AVAILABLE'] = bool(conf.check_cfg(
			package=package, args='--cflags --libs',
			uselib_store=uselib, mandatory=False))

	# daoDAQ requires CFITSIO's unsigned 64-bit image/data constants.
	# A .pc file alone may refer to headers that are too old or shadowed.
	if conf.env.CFITSIO_AVAILABLE:
		conf.env.CFITSIO_AVAILABLE = bool(conf.check_cxx(
			fragment="""#include <fitsio.h>
int main() {
    float version;
    fits_get_version(&version);
    return TULONGLONG == 0 || ULONGLONG_IMG == 0;
}""",
			uselib='cfitsio', mandatory=False,
			msg='Checking for usable CFITSIO with unsigned 64-bit support'))

	# Enable draft API support
	conf.env.CFLAGS += ['-DZMQ_BUILD_DRAFT_API']
	conf.env.CXXFLAGS += ['-DZMQ_BUILD_DRAFT_API']

	# Both consumers include CLI/CLI.hpp; verify that exact include path,
	# even when pkg-config reports CLI11 as installed.
	conf.check_cfg(package='CLI11', args='--cflags --libs',
		uselib_store='CLI11', mandatory=False)
	conf.env.HAVE_CLI11 = bool(conf.check_cxx(
		header_name='CLI/CLI.hpp', uselib='CLI11', mandatory=False))

	# Check for CUDA
	conf.env.CUDA_AVAILABLE = False  # Default to False
	try:
		nvcc_path = conf.find_program('nvcc', var='NVCC')
		if isinstance(nvcc_path, list):
			nvcc = nvcc_path[0]
		else:
			nvcc = nvcc_path
		conf.env.CUDA_PATH = os.path.dirname(os.path.dirname(nvcc))
		conf.env.INCLUDES_CUDA = [os.path.join(conf.env.CUDA_PATH, 'include')]
		conf.env.LIBPATH_CUDA = [os.path.join(conf.env.CUDA_PATH, 'lib64')]
		conf.env.LIB_CUDA = ['cudart']

		# Check that cuda_runtime.h exists
		conf.check(header_name='cuda_runtime.h', includes=conf.env.INCLUDES_CUDA)
		# Check that cudart lib is there
		conf.check_cxx(lib='cudart', libpath=conf.env.LIBPATH_CUDA)

		conf.env.CUDA_AVAILABLE = True
		print('CUDA detected: enabling GPU build.')
	except Exception as e:
		print('CUDA not found or incomplete: skipping GPU.', e)

	# Check for BLAS. Prefer 'openblas': daoMvM calls openblas_set_num_threads,
	# and a generic 'blas' .pc may resolve to reference BLAS (-lblas).
	conf.env.BLAS_AVAILABLE = False  # Default to False
	try:
		conf.check_cfg(package='openblas', args='--cflags --libs', uselib_store='BLAS')
		conf.env.BLAS_AVAILABLE = True
		print("OpenBLAS detected: enabling BLAS build.")
	except:
		try:
			conf.check_cfg(package='blas', args='--cflags --libs', uselib_store='BLAS')
			conf.env.BLAS_AVAILABLE = True
			print("BLAS detected: enabling BLAS build.")
		except:
			print("BLAS not found: skipping BLAS.")
	# Homebrew's openblas.pc exports -fopenmp, which Apple clang rejects;
	# callers only need the cblas headers, not OpenMP.
	if Utils.unversioned_sys_platform() == 'darwin':
		for var in ('CFLAGS_BLAS', 'CXXFLAGS_BLAS'):
			conf.env[var] = [f for f in conf.env[var] if f != '-fopenmp']

	# Check for FFTW (single- and double-precision; both required to enable
	# the FFT-based correlation centroider, daoToolsCorrFFT).
	conf.env.FFTW_AVAILABLE = False  # Default to False
	try:
		conf.check_cfg(package='fftw3f', args='--cflags --libs', uselib_store='FFTW3F')
		conf.check_cfg(package='fftw3',  args='--cflags --libs', uselib_store='FFTW3')
		conf.env.FFTW_AVAILABLE = True
		print("FFTW (single+double) detected: enabling FFT correlation centroider build.")
	except:
		print("FFTW not found (need both fftw3f and fftw3): skipping FFT correlation centroider.")

	# Rust tools (gui/shm/<name>/Cargo.toml: daoShmTui), built by cargo when it is found and recent
	# enough; never required.
	conf.env.RUST_AVAILABLE = False  # Default to False
	# all three read and write the SHMs through daoBase's Rust client (libdao)
	dao_rust_why = '' if getattr(conf.options, 'without_rust', False) else dao_rust_missing(conf)
	if getattr(conf.options, 'without_rust', False):
		print("--without-rust: skipping daoShmTui.")
	elif dao_rust_why:
		print("Skipping the Rust tools: daoShmTui, daoShmViewerGpui, daoShmViewerEgui (%s)." % dao_rust_why)
	else:
		try:
			conf.find_program('cargo', var='CARGO')
			conf.find_program('rustc', var='RUSTC')
			out = conf.cmd_and_log(conf.env.RUSTC + ['--version'], quiet=Context.BOTH)   # "rustc 1.75.0 (...)"
			ver = tuple(int(x) for x in out.split()[1].split('-')[0].split('.')[:2])
			if ver < RUST_MIN:
				raise ValueError('rustc %s < %d.%d' % (('.'.join(map(str, ver)),) + RUST_MIN))
			conf.env.RUST_AVAILABLE = True
			print("Rust %s detected: building daoShmTui (gui/shm/daoShmTui)." % '.'.join(map(str, ver)))
		except Exception as e:
			print("Rust (cargo, rustc >= 1.75) not found: skipping daoShmTui.", e)

	# daoShmViewerGpui (gui/shm/daoShmViewerGpui, GPUI / gpui-kit): Rust >= 1.100 through rustup
	# (its rust-toolchain.toml picks the toolchain, the system Rust is left alone) and the
	# X11 / Wayland / font development files; never required.
	conf.env.GPUI_AVAILABLE = False
	if getattr(conf.options, 'without_rust', False) or getattr(conf.options, 'without_gpui', False):
		print("--without-rust / --without-gpui: skipping daoShmViewerGpui.")
	elif dao_rust_why:
		pass
	else:
		why = gpui_missing(conf)
		if why:
			print("Skipping daoShmViewerGpui (%s)." % why)
		else:
			conf.env.GPUI_AVAILABLE = True
			print("Rust >= %d.%d (rustup) and the GPUI libraries detected: building daoShmViewerGpui "
			      "(gui/shm/daoShmViewerGpui; the first build takes several minutes)." % GPUI_RUST_MIN)

	# daoShmViewerEgui (gui/shm/daoShmViewerEgui, egui / eframe on OpenGL): the same rustup
	# toolchain; no development package (X11, Wayland and OpenGL are loaded at run time).
	conf.env.EGUI_AVAILABLE = False
	if getattr(conf.options, 'without_rust', False) or getattr(conf.options, 'without_egui', False):
		print("--without-rust / --without-egui: skipping daoShmViewerEgui.")
	elif dao_rust_why:
		pass
	else:
		why = rustup_missing(conf, 'daoShmViewerEgui', 'CARGO_EGUI')
		if why:
			print("Skipping daoShmViewerEgui (%s)." % why)
		else:
			conf.env.EGUI_AVAILABLE = True
			print("Rust >= %d.%d (rustup) detected: building daoShmViewerEgui (gui/shm/daoShmViewerEgui)."
			      % GPUI_RUST_MIN)

def build(bld):
	bld.env.DEFINES=['WAF=1']
	bld.recurse('src')
	bld.recurse('apps')
	bld.recurse('tests')

	# include
	files = glob.glob('include/*.h')
	for file in files:
		bld.install_files(bld.env.PREFIX+'/include', file, relative_trick=False)
	files = glob.glob('include/*.hpp')
	for file in files:
		bld.install_files(bld.env.PREFIX+'/include', file, relative_trick=False)
	# src (and the DAQ's Python library)
	for file in glob.glob('src/*.py') + glob.glob('src/python/*.py') + glob.glob('apps/daoDAQ/python/*.py'):
		bld.install_files(bld.env.PREFIX+'/python', file, relative_trick=False)
	# apps and gui, sorted by function in sub-folders, installed flat: the programs in
	# bin, the Qt Designer files in data
	for file in glob.glob('apps/**/*.py', recursive=True) + glob.glob('gui/**/*.py', recursive=True):
		if '/python/' not in file and '/daoShmTui/' not in file:
			bld.install_files(bld.env.PREFIX+'/bin', file, chmod=0o0755, relative_trick=False)
	# daoShmViewer: starts one of the SHM viewers (-py, -egui, -gpui, -tui, -web)
	bld.install_files(bld.env.PREFIX+'/bin', 'gui/shm/daoShmViewer', chmod=0o0755, relative_trick=False)
	for file in glob.glob('gui/**/*.ui', recursive=True) + glob.glob('apps/daoDAQ/gui/*.ui'):
		bld.install_files(bld.env.PREFIX+'/data', file, relative_trick=False)
	# daoShmWebViewer.py's page
	for file in glob.glob('gui/shm/web/daoShmViewer/*'):
		bld.install_files(bld.env.PREFIX+'/data/web/daoShmViewer', file, relative_trick=False)
	# config
	files = glob.glob('config/daq/*.yaml')
	for file in files:
		bld.install_files(bld.env.PREFIX+'/config/daq', file, relative_trick=False)
	# default daoDAQ root_storage (config/daq/default.yaml): ${DAOROOT}/telemetry
	if bld.cmd == 'install':
		bld.add_post_fun(make_telemetry_dir)
	# script
	files = glob.glob('scripts/*')
	for file in files:
		bld.install_files(bld.env.PREFIX+'/bin', file, chmod=0o0755, relative_trick=False)
	# daoNewPipeline.py's project templates, the tree as it is (the scripts and apps
	# stay executable); found there through $DAOROOT/share/daoTools/templates
	for root, dirs, names in os.walk('templates'):
		dirs[:] = [d for d in dirs if d != '__pycache__']
		for name in names:
			if name.endswith(('.pyc', '.pyo')):
				continue
			file = os.path.join(root, name)
			mode = 0o0755 if os.access(file, os.X_OK) else 0o0644
			bld.install_files(bld.env.PREFIX + '/share/daoTools/' + root, file, chmod=mode,
			                  relative_trick=False)
	# Rust tools: cargo builds them (its own incremental build: nothing to do when nothing
	# changed); a failed cargo build (offline, crates never fetched) warns, it does not stop
	# the rest. Installed after the build, when built.
	if bld.cmd in ('build', 'install'):
		for name in rust_tools(bld):
			bld(rule=cargo_build, name=name, always=True, rust_tool=name)
		if bld.cmd == 'install' and rust_tools(bld):
			bld.add_post_fun(install_rust_tools)

RUST_MIN = (1, 75)              # gui/shm/<name>/Cargo.toml rust-version
GPUI_RUST_MIN = (1, 100)        # gpui-kit's and egui's (gui/shm/daoShmViewer{Gpui,Egui}/rust-toolchain.toml)
# gui/shm/<name>, binary <name>: (the cargo it is built with, its own target directory)
RUST_TOOLS = {'daoShmTui': ('CARGO', 'cargo'), 'daoShmViewerGpui': ('CARGO_GPUI', 'cargo-gpui'),
              'daoShmViewerEgui': ('CARGO_EGUI', 'cargo-egui')}
RUST_FLAGS = {'CARGO': 'RUST_AVAILABLE', 'CARGO_GPUI': 'GPUI_AVAILABLE', 'CARGO_EGUI': 'EGUI_AVAILABLE'}
# the system packages (Debian / Ubuntu names) of the pkg-config modules GPUI links
GPUI_PKGS = {'xkbcommon': 'libxkbcommon-dev', 'xkbcommon-x11': 'libxkbcommon-x11-dev',
             'x11-xcb': 'libx11-xcb-dev', 'xcb': 'libxcb1-dev', 'wayland-client': 'libwayland-dev',
             'fontconfig': 'libfontconfig-dev', 'freetype2': 'libfreetype-dev'}

def rust_tools(ctx):
	"""The Rust tools configure found a toolchain for."""
	return [name for name, (var, _) in RUST_TOOLS.items()
	        if ctx.env[RUST_FLAGS[var]]]

def gpui_missing(conf):
	"""Why daoShmViewerGpui cannot be built here ('' when it can); sets CARGO_GPUI."""
	import subprocess
	why = rustup_missing(conf, 'daoShmViewerGpui', 'CARGO_GPUI')
	if why:
		return why
	missing = [pkg for mod, pkg in GPUI_PKGS.items()
	           if subprocess.run(['pkg-config', '--exists', mod]).returncode != 0]
	if missing:
		conf.env.CARGO_GPUI = []
		return 'missing development packages: ' + ' '.join(missing)
	return ''

def rustup_missing(conf, name, var):
	"""Why gui/shm/<name> cannot be built with the rustup toolchain of its rust-toolchain.toml
	('' when it can; then sets var, its cargo)."""
	import shutil, subprocess
	rustup = shutil.which('rustup') or os.path.expanduser('~/.cargo/bin/rustup')
	if not os.path.isfile(rustup):
		return 'needs rustup with Rust >= %d.%d: https://rustup.rs' % GPUI_RUST_MIN
	cargo, rustc = os.path.join(os.path.dirname(rustup), 'cargo'), os.path.join(os.path.dirname(rustup), 'rustc')
	project = os.path.join(conf.path.abspath(), 'gui', 'shm', name)
	env = dict(os.environ, RUSTUP_AUTO_INSTALL='0')     # never install a toolchain silently
	try:
		out = subprocess.run([rustc, '--version'], cwd=project, env=env, capture_output=True,
		                     text=True).stdout                   # the rust-toolchain.toml one
		ver = tuple(int(x) for x in out.split()[1].split('-')[0].split('.')[:2])
	except Exception:
		import re
		toml = open(os.path.join(project, 'rust-toolchain.toml')).read()
		channel = re.search(r'channel\s*=\s*"([^"]+)"', toml).group(1)
		return 'its Rust toolchain is not installed: rustup toolchain install %s --profile minimal' % channel
	if ver < GPUI_RUST_MIN:
		return 'rustc %d.%d < %d.%d' % (ver + GPUI_RUST_MIN)
	conf.env[var] = [cargo]
	return ''

def dao_rust_missing(conf):
	"""Why the Rust tools cannot use daoBase's Rust client ('' when they can). daoBase's
	waf install puts it in $DAOROOT/rust/dao (when it found cargo and libclang); its
	bindgen needs libclang here too. Links gui/shm/daoBase-rust to it (their Cargo.toml)."""
	root = os.environ.get('DAOROOT') or conf.env.PREFIX
	crate = os.path.join(root, 'rust', 'dao')
	if not os.path.isfile(os.path.join(crate, 'Cargo.toml')):
		return ("daoBase's Rust client is not installed in %s: install daoBase with cargo and "
		        "libclang found" % crate)
	if not find_libclang():
		return 'no libclang, for bindgen: apt install libclang-dev, dnf install clang-devel, brew install llvm'
	link = os.path.join(conf.path.abspath(), 'gui', 'shm', 'daoBase-rust')
	if os.path.realpath(link) != os.path.realpath(crate):
		if os.path.islink(link):
			os.remove(link)
		os.symlink(crate, link)
	return ''

def find_libclang():
	"""Whether bindgen will find libclang: $LIBCLANG_PATH, the usual LLVM folders, or the
	linker cache (the same check as daoBase's)."""
	dirs = [os.environ.get('LIBCLANG_PATH', '')]
	dirs += glob.glob('/usr/lib/llvm-*/lib') + glob.glob('/usr/lib64/llvm*/lib')
	dirs += ['/usr/lib', '/usr/lib64', '/usr/lib/x86_64-linux-gnu', '/usr/lib/aarch64-linux-gnu',
	         '/opt/homebrew/opt/llvm/lib', '/usr/local/opt/llvm/lib',
	         '/Library/Developer/CommandLineTools/usr/lib',
	         '/Applications/Xcode.app/Contents/Developer/Toolchains/XcodeDefault.xctoolchain/usr/lib']
	for d in dirs:
		if d and (glob.glob(os.path.join(d, 'libclang*.so*')) or glob.glob(os.path.join(d, 'libclang*.dylib'))):
			return True
	try:
		import subprocess
		return 'libclang' in subprocess.run(['ldconfig', '-p'], capture_output=True, text=True).stdout
	except OSError:
		return False

def rust_target_dir(ctx, name='daoShmTui'):
	return os.path.join(ctx.bldnode.abspath(), RUST_TOOLS[name][1])

def cargo_build(task):
	gen = task.generator
	name = gen.rust_tool
	var, _ = RUST_TOOLS[name]
	project = os.path.join(gen.bld.srcnode.abspath(), 'gui', 'shm', name)
	cmd = gen.env[var] + ['build', '--release', '--locked', '--manifest-path',
	                      os.path.join(project, 'Cargo.toml'), '--target-dir', rust_target_dir(gen.bld, name)]
	# run in the project: rustup takes the toolchain of its rust-toolchain.toml from there
	env = dict(os.environ, RUSTUP_AUTO_INSTALL='0')
	env.setdefault('DAOROOT', gen.env.PREFIX)      # libdao: link and rpath (daoBase's Rust client)
	if var != 'CARGO':
		Logs.info('%s: cargo build (the first one takes several minutes)' % name)
	try:
		gen.bld.cmd_and_log(cmd, quiet=Context.BOTH, output=Context.BOTH, cwd=project, env=env)
	except Exception as e:
		tail = '\n'.join((getattr(e, 'stderr', '') or str(e)).strip().splitlines()[-6:])
		Logs.warn('%s not built (cargo failed; offline? build it later with: cd gui/shm/%s && '
		          'cargo build --release --locked):\n%s' % (name, name, tail))
	return 0

def install_rust_tools(ctx):
	import shutil
	from waflib import Options
	bindir = os.path.join(ctx.env.PREFIX, 'bin')
	if Options.options.destdir:
		bindir = os.path.join(Options.options.destdir, bindir.lstrip(os.sep))
	for name in rust_tools(ctx):
		src = os.path.join(rust_target_dir(ctx, name), 'release', name)
		if not os.path.isfile(src):
			continue                    # not built (said why during the build)
		os.makedirs(bindir, exist_ok=True)
		dst = os.path.join(bindir, name)
		shutil.copy2(src, dst + '.tmp')
		os.chmod(dst + '.tmp', 0o755)
		os.replace(dst + '.tmp', dst)   # replaces a running binary safely
		Logs.info('+ install %s (from %s)' % (dst, src))

def make_telemetry_dir(ctx):
	from waflib import Options
	path = os.path.join(ctx.env.PREFIX, 'telemetry')
	if Options.options.destdir:
		path = os.path.join(Options.options.destdir, path.lstrip(os.sep))
	os.makedirs(path, exist_ok=True)

docs = 'docs'

def build_docs(conf):
	os.system("doxygen docs/Doxyfile")
	os.system(f"make -C {docs} html")

def clean_docs(conf):
	os.system(f"make -C {docs} clean")
