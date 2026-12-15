# -*- coding: utf-8 -*-
{
    'name': 'Channable Connector by Luumos',
    'version': '18.0.1.0.0',
    'category': 'Sales/Sales',
    'summary': 'Marketplace orders, shipments, cancellations, returns and '
               'stock between Channable and Odoo, plus a product feed',
    'description': """
Connects Odoo to the Channable order API.

- Marketplace orders (Amazon, Bol, Kaufland, Zalando and every other channel
  connected in Channable) become sales orders, with the marketplace price,
  shipping and fees.
- Shipments and tracking numbers, cancellations and return decisions go back
  to the marketplace through Channable.
- Marketplace returns appear in Odoo with their reason, and create the
  incoming transfer.
- Stock levels are sent whenever they change.
- A private XML product feed supplies products, prices and stock to Channable.
""",
    'author': 'Luumos',
    'maintainer': 'Luumos',
    'website': 'https://luumos.ch',
    'license': 'LGPL-3',
    'depends': ['stock_delivery'],
    'data': [
        'security/luumos_channable_security.xml',
        'security/ir.model.access.csv',
        'data/product_data.xml',
        'data/ir_cron_data.xml',
        'views/luumos_channable_connector_views.xml',
        'views/luumos_channable_job_views.xml',
        'views/luumos_channable_return_views.xml',
        'views/luumos_channable_listing_views.xml',
        'views/luumos_channable_log_views.xml',
        'views/luumos_channable_transporter_views.xml',
        'views/delivery_carrier_views.xml',
        'views/product_views.xml',
        'views/sale_order_views.xml',
        'views/stock_picking_views.xml',
        'views/menus.xml',
    ],
    'external_dependencies': {'python': ['requests']},
    'installable': True,
    'application': True,
}
