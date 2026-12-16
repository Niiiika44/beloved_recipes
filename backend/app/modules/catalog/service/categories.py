from app.modules.catalog.service.dto import CategoryDTO
from app.modules.catalog.service.ports.unit_of_work import UnitOfWork


async def list_categories(uow: UnitOfWork) -> list[CategoryDTO]:
    async with uow:
        categories = await uow.categories.list_all()
    return categories
