import { useMemo } from "react"
import DataTable, { dataColumns } from "@/components/DataTable"
import { Button } from "@/components/ui/button"

type ExtraField = {
  column: number
  header: string
  value: string | number | boolean
}

export type VendorProfile = {
  capabilities: string
  certifications: string[]
  price_band_low: number | string | null
  price_band_high: number | string | null
  currency: string
  warranty_months: number | null
  lead_time_days: number | null
  region: string
  source: "seed" | "import" | "manual"
  updated_at: string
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
  profile: VendorProfile | null
}

const unknown = <span className="text-muted-foreground">Unknown</span>
const money = (value: number | string) => Number(value).toLocaleString(undefined, { maximumFractionDigits: 0 })

export function priceBand(profile: VendorProfile | null) {
  if (!profile || profile.price_band_low === null || profile.price_band_high === null) return null
  const low = money(profile.price_band_low), high = money(profile.price_band_high)
  return `${profile.currency} ${low === high ? low : `${low}–${high}`}`
}

const columnHelper = dataColumns<Vendor>()

export default function VendorTable({ vendors, onEdit }: { vendors: Vendor[]; onEdit?: (vendor: Vendor) => void }) {
  const columns = useMemo(() => columnHelper.columns([
    columnHelper.accessor("company_name", {
      header: "Company",
      meta: { cellClassName: "max-w-64", rowHeader: true },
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
    columnHelper.display({
      id: "price", header: "Price band",
      meta: { headerClassName: "text-right", cellClassName: "text-right whitespace-nowrap tabular-nums" },
      cell: ({ row }) => priceBand(row.original.profile) ?? unknown,
    }),
    columnHelper.display({
      id: "warranty", header: "Warranty", meta: { cellClassName: "whitespace-nowrap" },
      cell: ({ row }) => row.original.profile?.warranty_months != null
        ? `${row.original.profile.warranty_months} months` : unknown,
    }),
    columnHelper.display({
      id: "lead", header: "Lead time", meta: { cellClassName: "whitespace-nowrap" },
      cell: ({ row }) => row.original.profile?.lead_time_days != null
        ? `${row.original.profile.lead_time_days} days` : unknown,
    }),
    ...(onEdit ? [columnHelper.display({
      id: "edit", header: () => <span className="sr-only">Actions</span>,
      cell: ({ row }) => <Button size="sm" variant="outline" onClick={() => onEdit(row.original)}>
        Edit profile<span className="sr-only"> for {row.original.company_name}</span>
      </Button>,
    })] : []),
  ]), [onEdit])
  return <DataTable label="Vendors" rows={vendors} columns={columns} rowId={(vendor) => String(vendor.id)} />
}
