import DataTable, { dataColumns } from "@/components/DataTable"

type ExtraField = {
  column: number
  header: string
  value: string | number | boolean
}

export type Vendor = {
  id: number
  name: string
  company_name: string
  contact_email: string
  category: string
  extra_fields: ExtraField[]
  source_url: string
  source_sheet: string
  source_row: number
  suggested_category: string | null
  classification_status: "pending" | "suggested" | "no_suggestion"
}

const columnHelper = dataColumns<Vendor>()
const columns = columnHelper.columns([
  columnHelper.accessor("company_name", {
    header: "Company",
    meta: { cellClassName: "max-w-64 font-medium wrap-anywhere", rowHeader: true },
  }),
  columnHelper.accessor("name", {
    header: "Contact",
    meta: { cellClassName: "max-w-72 wrap-anywhere" },
    cell: ({ getValue, row }) => (
      <>
        <p>{getValue()}</p>
        <p className="text-muted-foreground">{row.original.contact_email}</p>
      </>
    ),
  }),
  columnHelper.accessor("category", {
    header: "Source category",
    meta: { cellClassName: "max-w-52 wrap-anywhere" },
  }),
])

export default function VendorTable({ vendors }: { vendors: Vendor[] }) {
  return <DataTable label="Vendors" rows={vendors} columns={columns} rowId={(vendor) => String(vendor.id)} />
}
