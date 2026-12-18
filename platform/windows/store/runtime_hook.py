"""Initialize the MSIX writable profile before application modules load."""
from core.distribution import bootstrap

profile = bootstrap()
if profile is not None:
    from core.store_seed import install

    install(profile)
