from toolbox.models import MODULE_ORDER


class Module:
    def __init__(self, name):
        if name not in MODULE_ORDER:
            raise ValueError("未知模块：" + name)
        self.name = name

    def precheck(self, task, settings=None):
        from toolbox.materials import precheck_module
        return precheck_module(task, self.name, settings)

    async def read_current(self, driver):
        return await driver.read_current(self.name)

    async def delete(self, driver):
        await driver.delete(self.name)

    async def add(self, driver, material):
        await driver.add(self.name, material)

    async def verify(self, driver, material):
        return await driver.verify(self.name, material)

    async def readback(self, driver, material):
        return await driver.readback(self.name, material)


MODULES = {name: Module(name) for name in MODULE_ORDER}
