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
	               help='do not build the Rust tools (daoShmTui) even when cargo is found')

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
	if getattr(conf.options, 'without_rust', False):
		print("--without-rust: skipping daoShmTui.")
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
	if bld.env.RUST_AVAILABLE and bld.cmd in ('build', 'install'):
		for name in RUST_TOOLS:
			bld(rule=cargo_build, name=name, always=True, rust_tool=name)
		if bld.cmd == 'install':
			bld.add_post_fun(install_rust_tools)

RUST_MIN = (1, 75)              # gui/shm/<name>/Cargo.toml rust-version
RUST_TOOLS = ['daoShmTui']      # gui/shm/<name>, binary <name>

def rust_target_dir(ctx):
	return os.path.join(ctx.bldnode.abspath(), 'cargo')

def cargo_build(task):
	gen = task.generator
	name = gen.rust_tool
	manifest = os.path.join(gen.bld.srcnode.abspath(), 'gui', 'shm', name, 'Cargo.toml')
	cmd = gen.env.CARGO + ['build', '--release', '--locked', '--manifest-path', manifest,
	                       '--target-dir', rust_target_dir(gen.bld)]
	try:
		gen.bld.cmd_and_log(cmd, quiet=Context.BOTH, output=Context.BOTH)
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
	for name in RUST_TOOLS:
		src = os.path.join(rust_target_dir(ctx), 'release', name)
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
