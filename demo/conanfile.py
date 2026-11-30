from conan import ConanFile
from conan.tools.cmake import CMakeToolchain


class Demo(ConanFile):
    settings = 'os', 'arch', 'compiler', 'build_type'
    options = {'product': ['road', 'trail']}
    default_options = {'product': 'road'}

    def generate(self):
        toolchain = CMakeToolchain(self)
        toolchain.variables['DEVICE_PRODUCT'] = str(self.options.product)
        toolchain.generate()
