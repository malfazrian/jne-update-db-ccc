import pandas as pd
from template_saver import save_excel_without_formulas
import numpy as np
import os
import warnings
from openpyxl import Workbook
from openpyxl.utils import get_column_letter
from parse_dates import normalize_all_dates
from openpyxl.worksheet.table import Table, TableStyleInfo

def clean_excel_string(value):
    if isinstance(value, str):
        # Hapus karakter ilegal Excel
        return ''.join(ch for ch in value if ch >= " " or ch == "\n")
    return value

def extract_awb_ccc(input_path: str, reference_path: str, reference_sheet: str, output_path: str):
    print(f"Membaca file input: {input_path}")
    df = pd.read_csv(input_path, dtype={"Cnote Cust No": str}, encoding="utf-8", engine="python")
    print("Total data awal:", len(df))

    print(f"Membaca referensi: {reference_path} (Sheet: {reference_sheet})")
    ref_df = pd.read_excel(reference_path, sheet_name=reference_sheet, dtype={"CUST_ID": str})

    print("Melakukan proses join...")
    df = df.merge(
        ref_df[["CUST_ID", "CUST_BRANCH", "BIG_GROUPING_CUST"]],
        how="left",
        left_on="Cnote Cust No",
        right_on="CUST_ID"
    )
    print("Setelah join:", len(df))

    # Filter: Hapus baris tanpa BIG_GROUPING_CUST
    before = len(df)
    df = df[df["BIG_GROUPING_CUST"].notna()]
    print(f"Hapus BIG_GROUPING_CUST null: {before} → {len(df)}")

    # Filter: Hapus baris dengan prefix tertentu di Cnote
    prefixes = ("'RT", "'FW", "'RF", "'RMA")
    before = len(df)
    df = df[~df["Cnote"].astype(str).str.startswith(prefixes)]
    print(f"Hapus prefix Cnote tertentu: {before} → {len(df)}")

    df["CUST_BRANCH"] = df["CUST_BRANCH"].str.strip()
    df["Cnote Origin"] = df["Cnote Origin"].str.strip()

    # anggap NULL = NA
    mask_na = df["CUST_BRANCH"].isna() | (df["CUST_BRANCH"].str.upper() == "NA")

    mask_prefix = (
        df["CUST_BRANCH"].notna() &
        (df["CUST_BRANCH"].str.len() >= 3) &
        (df["Cnote Origin"].str.len() >= 3) &
        (df["CUST_BRANCH"].str[:3].str.upper() ==
        df["Cnote Origin"].str[:3].str.upper())
    )

    before = len(df)
    df = df[mask_na | mask_prefix]
    print(f"Setelah filter BRANCH: {before} → {len(df)}")

    # Ambil hanya kolom Cnote
    cnote_only = df[["Cnote"]]

    # Simpan hasil
    base_name = os.path.splitext(os.path.basename(input_path))[0]
    output_file = os.path.join(output_path, base_name + ".csv")

    os.makedirs(output_path, exist_ok=True)
    print(f"Menyimpan file hasil ke: {output_file}")

    try:
        cnote_only.to_csv(output_file, index=False, header=False, encoding="utf-8")
        if os.path.exists(output_file):
            print("File berhasil disimpan.")
            return output_file
        else:
            print("Gagal menyimpan file meskipun tidak error eksplisit.")
            return None
    except Exception as e:
        print(f"Exception saat menyimpan file: {e}")

def extract_awb_from_excel(file_path):
    awb_values = set()
    xls = pd.ExcelFile(file_path)

    for sheet in xls.sheet_names:
        try:
            df_sample = pd.read_excel(file_path, sheet_name=sheet, nrows=1)
            lower_columns = [col.lower().strip() for col in df_sample.columns]

            if "awb" in lower_columns:
                original_awb_col = df_sample.columns[lower_columns.index("awb")]
            else:
                # Gunakan kolom pertama jika "awb" tidak ditemukan
                original_awb_col = df_sample.columns[0]
                print(f"[{sheet}] Kolom 'awb' tidak ditemukan, gunakan kolom pertama: {original_awb_col}")

            df = pd.read_excel(file_path, sheet_name=sheet, usecols=[original_awb_col], dtype=str)
            df[original_awb_col] = df[original_awb_col].astype(str).str.strip()
            awb_values.update(df[original_awb_col].dropna().tolist())

        except Exception as e:
            print(f"Gagal membaca sheet '{sheet}' di file '{file_path}': {e}")
    return awb_values

def extract_awb_from_csv(file_path):
    try:
        df_sample = pd.read_csv(file_path, nrows=1)
        lower_columns = [col.lower().strip() for col in df_sample.columns]

        if "awb" in lower_columns:
            original_awb_col = df_sample.columns[lower_columns.index("awb")]
        else:
            # Gunakan kolom pertama jika "awb" tidak ditemukan
            original_awb_col = df_sample.columns[0]
            print(f"Kolom 'awb' tidak ditemukan, gunakan kolom pertama: {original_awb_col}")

        df = pd.read_csv(file_path, usecols=[original_awb_col], dtype=str)
        df[original_awb_col] = df[original_awb_col].astype(str).str.strip()
        return set(df[original_awb_col].dropna().tolist())

    except Exception as e:
        print(f"Gagal membaca file CSV '{file_path}': {e}")
        return set()

def extract_all_awbs_from_folder(folder_path):
    all_files = [f for f in os.listdir(folder_path) if f.endswith((".xlsx", ".csv"))]
    awb_set = set()

    for file in all_files:
        file_path = os.path.join(folder_path, file)
        try:
            if file.endswith(".xlsx"):
                awb_set.update(extract_awb_from_excel(file_path))
            elif file.endswith(".csv"):
                awb_set.update(extract_awb_from_csv(file_path))
        except Exception as e:
            print(f"Gagal memproses file '{file}': {e}")
    
    return awb_set

def save_awbs_to_csv(awb_set, output_path):
    awb_list = [f"'{awb}" for awb in sorted(awb_set)]
    df_awb = pd.DataFrame(awb_list, columns=["AWB"])
    df_awb.to_csv(output_path, index=False, header=False, encoding="utf-8")
    print(f"Proses selesai! Data AWB disimpan di: {output_path}")

def save_df_as_excel_table(df: pd.DataFrame, output_excel_path: str, table_name: str = "DataTable"):
    wb = Workbook()
    ws = wb.active

    ws.append(df.columns.tolist())
    for row in df.itertuples(index=False):
        ws.append(list(row))

    max_row = ws.max_row
    max_col = ws.max_column
    col_letter = ws.cell(row=1, column=max_col).column_letter
    table_range = f"A1:{col_letter}{max_row}"

    tab = Table(displayName=table_name, ref=table_range)
    style = TableStyleInfo(name="None")
    tab.tableStyleInfo = style
    ws.add_table(tab)

    for column_cells in ws.columns:
        length = max(len(str(cell.value)) if cell.value is not None else 0 for cell in column_cells)
        col_letter = column_cells[0].column_letter
        ws.column_dimensions[col_letter].width = length + 2

    wb.save(output_excel_path)
    print(f"File berhasil disimpan dengan tabel: {output_excel_path}")

def process_awb_status(
    input_csv_path: str,
    status_pod_excel_path: str,
    output_excel_path: str
):
    """
    Proses data AWB dan update status, lalu simpan ke file Excel.
    """

    # Suppress pandas warnings
    warnings.filterwarnings("ignore", category=UserWarning)
    warnings.filterwarnings("ignore", category=FutureWarning)
    warnings.filterwarnings("ignore", message="DataFrame is highly fragmented*", category=pd.errors.PerformanceWarning)

    # 1. Baca data CSV
    df = pd.read_csv(input_csv_path, delimiter=',', encoding='latin1', quotechar='"', header=0)

    # 2. Ubah tipe data kolom tanggal
    df = normalize_all_dates(df)

    # 3. Ubah tipe data kolom integer
    int_columns = [
        'QTY', 'WEIGHT', 'GOODS_VALUE', 'INSURANCE_VALUE(+)', 'AMOUNT',
        'AGING', 'ETD', 'SLA', 'BILNOTE_AMOUNT', 'AGING_ONGOING',
        'CORRECT_AMOUNT'
    ]
    def to_int_safe(val):
        try:
            return int(val)
        except (ValueError, TypeError):
            return pd.NA
    for col in int_columns:
        if col in df.columns:
            df[col] = df[col].apply(to_int_safe).astype('Int64')

    # 4. Ubah tipe data kolom text
    text_columns = [
        'AWB', 'ID_ACCOUNT', 'SHIPPER_NAME', 'CONSIGNEE_NAME', 'ADDR1',
        'ADDR2', 'ADDR3', 'CONTACT', 'NOTELP', 'NOREF', 'ORIGIN', 'DEST',
        'SERVICE', 'GOODS_DESCR', 'INSURANCE_ID', 'INTRUCTION', 'NOTICE',
        'HOLD_REASON', 'RECEIVING', 'OUTBOUND_MANIFEST', 'INBOUND_MANIFEST',
        'USER_IM', 'MANIFEST_TRANSIT_AGEN', 'HVO_NO', 'HVO_HUB',
        'HVO_HUB_NAME', 'HVO_HUB_DESTINATION', 'HVO_HUB_DESTINATION_NAME',
        'HVI_NO', 'RUNSHEET_NO', 'RUNSHEET_COURIER_ID', 'RUNSHEET_COURIER_NAME',
        'CODING', 'STATUS_POD', 'STATUS_LATITUDE', 'STATUS_LONGITUDE',
        'CARRER', 'RECEIVED/REASON', 'WUS_OUTGOING_CODE', 'WUS_REMARKS',
        'INVOICED', 'AWB_CANCEL', 'COD_FLAG', 'BILNOTE_FLAG', 'REFNO_UOB',
        'SCO_NO', 'WO/DO/PO', 'NO_INVOICE', 'PAYMENT_TYPE', 'RESULT_1ST_ATTEMPT',
        'LATLONG_1ST_ATTEMPT', 'RESULT_2ND_ATTEMPT', 'LATLONG_2ND_ATTEMPT',
        'RESULT_LAST_ATTEMPT', 'LATLONG_LAST_ATTEMPT', 'PRA_RUNSHEET_NO',
        'PRA_RUNSHEET_NAME', 'CONNOTE_RETURN_RT', 'CONNOTE_RETURN_RF',
        'USER_CONNOTE', 'USER_ZONE_CONNOTE', 'CONFIRM_SHIPMENT_UNDEL',
        'TRANSIT_MANIFEST', 'TRANSIT_MANIFEST_USER', 'IREG_MANIFEST',
        'IREG_CODE', 'URL_TTD', 'URL_FOTO', 'USER_OM', 'USER_RECEIVING',
        'CLAIM_NO', 'CLAIM_DOC_NO', 'NO_CNOTE_FW', 'ORIGIN_FW', 'DEST_FW',
        'CODING_STATUS_FW', 'DESC_STATUS_FW', 'HBG_NO', '1ST_HVO_NO',
        '1ST_HVO_USER', 'LAST_HVO_NO', 'LAST_HVO_USER',
        'MANIFEST_TRANSIT_SUBAGEN_NO', 'MANIFEST_INBOUND_SUBAGEN_NO', 'BAG_NO',
        'LATEST_SM_NO', '1ST_PREVIOUS_SM_NO', '2ND_PREVIOUS_SM_NO',
        '1ST_TRANSIT_MANIFEST_NO', '2ND_TRANSIT_MANIFEST_NO',
        '3RD_TRANSIT_MANIFEST_NO', 'LAST_TRANSIT_MANIFEST_NO', 'MTI_USER',
        'MTS_USER', 'HO_COURIER_NO', 'IRREG_REMAKS', 'BPIK', 'ZONE_USER_ENTRI',
        'CORRECT_DESTINATION', 'CORRECT_SERVICE', 'HACB_NO', 'HACB_USER',
        'HBAG_NO', 'HBAG_USER', 'PICKUP_STATUS', 'PICKUP_COURIER_ID',
        '1ST_RUNSHEET_COURIERID', 'URL_CHAT', 'SINGLE_LEG', 'NO_RCW',
        'USER_RCW', 'NO_LPR', 'NO_RDO', 'NO_DO', 'PROJECT_KR', 'HO_OFFICE_NO',
        'LATEST_SM_ORIGIN', 'LATEST_SM_DEST', '1ST_PREVIOUS_SM_ORIGIN',
        '1ST_PREVIOUS_SM_DEST', '2ND_PREVIOUS_SM_ORIGIN', '2ND_PREVIOUS_SM_DEST'
    ]
    for col in text_columns:
        if col in df.columns:
            df[col] = df[col].astype(str)

    # 5. Ganti empty string dengan NaN
    for col in df.columns:
        if df[col].dtype == 'object':
            df[col] = df[col].replace(['', 'nan', 'None'], np.nan)

    # 6. Baca data referensi Status POD
    status_pod_df = pd.read_excel(status_pod_excel_path)

    # 7. Transformasi kolom status
    df['Jenis Pengiriman'] = np.where(
        (df['ORIGIN'].isna()) | (df['DEST'].isna()), 
        '',
        np.where(
            df['DEST'].str[:3] == df['ORIGIN'].str[:3],
            'Intracity',
            np.where(
                df['DEST'].str[:3] != df['ORIGIN'].str[:3],
                'Domestik',
                ''
            )
        )
    )

    df['Status Receiving'] = np.where(
        df['TGL_ENTRY'].isna(),
        'Invalid AWB',
        np.where(
            df['RECEIVING'].notna(),
            'Receiving',
            np.where(
                (df['RECEIVING'].isna()) & (df['HBAG_NO'].notna()),
                'Hbag',
                np.where(
                    (df['RECEIVING'].isna()) & (df['CODING'] == 'CL1'),
                    'Auto Closed Origin (CL1)',
                    np.where(
                        df['RECEIVING'].isna(),
                        'Un Receiving',
                        ''
                    )
                )
            )
        )
    )

    df['Status Outbound'] = np.where(
        df['IREG_MANIFEST'].notna(),
        'Outbound X-Ray',
        np.where(
            df['OUTBOUND_MANIFEST'].notna(),
            'Outbound',
            np.where(
                (df['HVO_NO'].notna()) & (df['Jenis Pengiriman'] == 'Intracity'),
                'HVO',
                'Un Manifest'
            )
        )
    )

    df['Status Inbound'] = np.where(
        df['INBOUND_MANIFEST'].notna(),
        'Inbound',
        np.where(
            df['PRA_RUNSHEET_NO'].notna(),
            'Pra-Runsheet',
            np.where(
                df['MANIFEST_INBOUND_SUBAGEN_NO'].notna(),
                'Inbound MTI',
                np.where(
                    df['MANIFEST_TRANSIT_SUBAGEN_NO'].notna(),
                    'Inbound MTS',
                    np.where(
                        df['NO_CNOTE_FW'].notna(),
                        'Inbound FW',
                        np.where(
                            df['HVI_NO'].str[:3] == df['DEST'].str[:3],
                            'HVI',
                            'Un Inbound'
                        )
                    )
                )
            )
        )
    )

    df['CEK_MANIFEST'] = np.where(
        df['Status Inbound'] != 'Un Inbound',
        'Inbound',
        np.where(
            (df['Status Inbound'] == 'Un Inbound') & (df['Status Outbound'] != 'Un Manifest'),
            'On Forward Destination',
            np.where(
                (df['Status Inbound'] == 'Un Inbound') & (df['Status Outbound'] == 'Un Manifest') & (df['Status Receiving'] == 'Receiving'),
                'Un Manifest',
                np.where(
                    (df['Status Inbound'] == 'Un Inbound') & (df['Status Outbound'] == 'Un Manifest') & (df['Status Receiving'] == 'Hbag'),
                    'Un Receiving',
                    df['Status Receiving']
                )
            )
        )
    )

    df['NEWCODING'] = np.where(df['CODING_STATUS_FW'].notna(), df['CODING_STATUS_FW'], df['CODING'])

    # Merge Status POD Update
    status_pod_df = status_pod_df.rename(
        columns={'POD_CODE': 'NEWCODING', 'Status POD Update': 'Status POD Update'}
    )

    df['NEWCODING'] = df['NEWCODING'].astype(str).str.strip()
    status_pod_df['NEWCODING'] = status_pod_df['NEWCODING'].astype(str).str.strip()

    df = pd.merge(
        df,
        status_pod_df[['NEWCODING', 'Status POD Update']],
        on='NEWCODING',
        how='left'
    )

    # Merge Status Irregularity
    status_pod_df = status_pod_df.rename(
        columns={'NEWCODING': 'IREG_CODE', 'Status POD Update': 'Status Irregularity'}
    )

    df['IREG_CODE'] = df['IREG_CODE'].astype(str).str.strip()
    status_pod_df['IREG_CODE'] = status_pod_df['IREG_CODE'].astype(str).str.strip()

    df = pd.merge(
        df,
        status_pod_df[['IREG_CODE', 'Status Irregularity']],
        on='IREG_CODE',
        how='left'
    )

    # Revisi Status
    df['Revisi CL1'] = np.where(
        df['Status POD Update'] != 'Auto Closed Origin (CL1)',
        df['Status POD Update'],
        np.where(
            (df['Status POD Update'] == 'Auto Closed Origin (CL1)') & (df['CEK_MANIFEST'] == 'Inbound'),
            'Open POD',
            np.where(
                (df['Status POD Update'] == 'Auto Closed Origin (CL1)') & (df['CEK_MANIFEST'] == 'On Forward Destination'),
                'On Forward Destination',
                np.where(
                    (df['Status POD Update'] == 'Auto Closed Origin (CL1)') & (df['CEK_MANIFEST'] == 'Auto Closed Origin (CL1)'),
                    'Auto Closed Origin (CL1)',
                    'Auto Closed Origin (CL1)'
                )
            )
        )
    )

    df['Revisi Invalid'] = np.where(
        df['Status Receiving'] == 'Invalid AWB',
        'Invalid AWB',
        df['Revisi CL1']
    )

    df['Revisi Status Origin'] = np.where(
        ((df['Revisi Invalid'].isna()) | (df['Revisi Invalid'] == 'Auto Closed Origin (CL1)')) & (df['AWB_CANCEL'] == 'Y'),
        'AWB Cancel',
        np.where(
            ((df['Revisi Invalid'].isna()) | (df['Revisi Invalid'] == 'Auto Closed Origin (CL1)')) & (df['AWB_CANCEL'].isna()) & (df['NEWCODING'] == 'CL1'),
            'Auto Closed Origin (CL1)',
            np.where(
                ((df['Revisi Invalid'].isna()) | (df['Revisi Invalid'] == 'Auto Closed Origin (CL1)')) & (df['AWB_CANCEL'].isna()) & (df['NEWCODING'] != 'CL1') & (df['CEK_MANIFEST'] != 'Inbound') & (df['Status Irregularity'] == 'Tidak Lolos X-Ray'),
                'Problem X-Ray',
                np.where(
                    ((df['Revisi Invalid'].isna()) | (df['Revisi Invalid'] == 'Auto Closed Origin (CL1)')) & (df['AWB_CANCEL'].isna()) & (df['NEWCODING'] != 'CL1') & (df['CEK_MANIFEST'] != 'Inbound') & (df['Status Irregularity'] != 'Tidak Lolos X-Ray'),
                    df['CEK_MANIFEST'],
                    df['Revisi Invalid']
                )
            )
        )
    )

    df['Revisi Status Open POD'] = np.where(
        (df['Revisi Status Origin'].isna()) & (df['DATE_RUNSHEET'].isna()),
        'Un Runsheet',
        np.where(
            (df['Revisi Status Origin'].isna()) & (df['RUNSHEET_NO'].notna()) & (df['DATE_RUNSHEET'].dt.date >= df['TGL_TARIK_REPORT'].dt.date),
            'On Delivery',
            np.where(
                (df['Revisi Status Origin'].isna()) & (df['RUNSHEET_NO'].notna()) & (df['DATE_RUNSHEET'].dt.date < df['TGL_TARIK_REPORT'].dt.date),
                'Open POD',
                df['Revisi Status Origin']
            )
        )
    )

    df['Revisi Status Un Runsheet'] = np.where(
        (df['Revisi Status Open POD'] == 'Un Runsheet') & (df['MANIFEST_TRANSIT_SUBAGEN_NO'].notna()),
        'On Forward to Last Destination City',
        df['Revisi Status Open POD']
    )

    df['Revisi Undel'] = np.where(
        df['Revisi Status Un Runsheet'] == 'Undel',
        np.where(
            df['DATE_RUNSHEET'].isna(),
            'Undel',
            np.where(
                df['DATE_RUNSHEET'].dt.date == df['TGL_TARIK_REPORT'].dt.date,
                'Undel',
                np.where(
                    df['DATE_RUNSHEET'].dt.date < df['TGL_TARIK_REPORT'].dt.date,
                    'Undel',
                    'On Delivery'
                )
            )
        ),
        df['Revisi Status Un Runsheet']
    )

    df['CONFIRM_SHIPMENT_UNDEL'] = (
        df['CONFIRM_SHIPMENT_UNDEL']
        .fillna('')
        .astype(str)
    )

    df['Revisi Hold WH'] = np.where(
        df['Revisi Undel'] == 'Undel',
        np.where(
            df['CONFIRM_SHIPMENT_UNDEL'] == '',
            'Undel',
            np.where(
                df['CONFIRM_SHIPMENT_UNDEL'].str.contains('WH', case=False),
                'Hold WH Destination',
                'Undel'
            )
        ),
        df['Revisi Undel']
    )

    df['Revisi Irreg'] = np.where(
        (df['Status Irregularity'].isin(['Damage', 'Missing'])) & 
        (df['CEK_MANIFEST'] != 'Inbound') &
        (~df['Revisi Hold WH'].isin([
            'Rejection Return', 'Return Shipper', 'Destroyed',
            'Auto Closed Breach (D25,D26)', 'Success', 'Claim Damage', 'RU Origin'
        ])),
        df['Status Irregularity'],
        df['Revisi Hold WH']
    )

    df = df.copy()

    # 8. Rename kolom akhir
    df = df.rename(columns={'Revisi Irreg': 'Status_Update'})

    # 9. Hapus kolom tidak diperlukan
    columns_to_drop = [
        'Revisi Hold WH', 'Jenis Pengiriman', 'Status Receiving', 'Status Outbound',
        'Status Inbound', 'CEK_MANIFEST', 'NEWCODING', 'Status POD Update',
        'Status Irregularity', 'Revisi CL1', 'Revisi Invalid', 'Revisi Status Origin',
        'Revisi Status Open POD', 'Revisi Undel', 'Revisi Status Un Runsheet'
    ]
    df = df.drop(columns=[col for col in columns_to_drop if col in df.columns])

    # 10. Reorder kolom
    final_columns_order = [
        "AWB", "ID_ACCOUNT", "SHIPPER_NAME", "TGL_ENTRY", "CONSIGNEE_NAME", 
        "ADDR1", "ADDR2", "ADDR3", "CONTACT", "NOTELP", "NOREF", "ORIGIN", 
        "DEST", "SERVICE", "QTY", "WEIGHT", "GOODS_DESCR", "INSURANCE_ID", 
        "GOODS_VALUE", "INSURANCE_VALUE(+)", "AMOUNT", "INTRUCTION", "NOTICE", 
        "HOLD_REASON", "RECEIVING", "RECEIVING_DATE", "OUTBOUND_MANIFEST", 
        "OUTBOUND_MANIFEST_DATE", "INBOUND_MANIFEST", "USER_IM", 
        "INBOUND_MANIFEST_DATE", "MANIFEST_TRANSIT_AGEN", "DATE_TRANSIT", 
        "HVO_NO", "HVO_DATE", "HVO_HUB", "HVO_HUB_NAME", "HVO_HUB_DESTINATION", 
        "HVO_HUB_DESTINATION_NAME", "HVI_NO", "HVI_DATE", "RUNSHEET_NO", 
        "DATE_RUNSHEET", "RUNSHEET_COURIER_ID", "RUNSHEET_COURIER_NAME", 
        "CODING", "STATUS_POD", "Status_Update", "TGL_RECEIVED", 
        "STATUS_LATITUDE", "STATUS_LONGITUDE", "AGING", "ETD", "SLA", "CARRER", 
        "RECEIVED/REASON", "TGL_UPDATE_STATUS_POD", "WUS_OUTGOING_CODE", 
        "WUS_REMARKS", "WUS_DATE", "INVOICED", "AWB_CANCEL", "COD_FLAG", 
        "BILNOTE_FLAG", "BILNOTE_AMOUNT", "REFNO_UOB", "SCO_NO", "WO/DO/PO", 
        "NO_INVOICE", "PAYMENT_TYPE", "DATE_1ST_ATTEMPT", "RESULT_1ST_ATTEMPT", 
        "LATLONG_1ST_ATTEMPT", "DATE_2ND_ATTEMPT", "RESULT_2ND_ATTEMPT", 
        "LATLONG_2ND_ATTEMPT", "DATE_LAST_ATTEMPT", "RESULT_LAST_ATTEMPT", 
        "LATLONG_LAST_ATTEMPT", "PRA_RUNSHEET_NO", "PRA_RUNSHEET_NAME", 
        "PRA_RUNSHEET_DATE", "CS3_DATE", "CONNOTE_RETURN_RT", 
        "DATE_CONNOTE_RETURN_RT", "CONNOTE_RETURN_RF", "DATE_CONNOTE_RETURN_RF", 
        "USER_CONNOTE", "USER_ZONE_CONNOTE", "CONFIRM_SHIPMENT_UNDEL", 
        "TRANSIT_MANIFEST", "TRANSIT_MANIFEST_DATE", "TRANSIT_MANIFEST_USER", 
        "IREG_MANIFEST", "IREG_CODE", "IREG_DATE", "URL_TTD", "URL_FOTO", 
        "USER_OM", "USER_RECEIVING", "AGING_ONGOING", "CLAIM_NO", "CLAIM_DOC_NO", 
        "CLAIM_DATE", "NO_CNOTE_FW", "ORIGIN_FW", "DEST_FW", "CODING_STATUS_FW", 
        "DESC_STATUS_FW", "HBG_NO", "HBG_DATE", "1ST_HVO_NO", "1ST_HVO_DATE", 
        "1ST_HVO_USER", "LAST_HVO_NO", "LAST_HVO_DATE", "LAST_HVO_USER", 
        "MANIFEST_TRANSIT_SUBAGEN_NO", "MANIFEST_TRANSIT_SUBAGEN_DATE", 
        "MANIFEST_INBOUND_SUBAGEN_NO", "MANIFEST_INBOUND_SUBAGEN_DATE", "BAG_NO", 
        "LATEST_SM_NO", "LATEST_SM_DATE", "1ST_PREVIOUS_SM_NO", 
        "1ST_PREVIOUS_SM_DATE", "2ND_PREVIOUS_SM_NO", "2ND_PREVIOUS_SM_DATE", 
        "1ST_TRANSIT_MANIFEST_NO", "1ST_TRANSIT_MANIFEST_DATE", 
        "2ND_TRANSIT_MANIFEST_NO", "2ND_TRANSIT_MANIFEST_DATE", 
        "3RD_TRANSIT_MANIFEST_NO", "3RD_TRANSIT_MANIFEST_DATE", 
        "LAST_TRANSIT_MANIFEST_NO", "LAST_TRANSIT_MANIFEST_DATE", "MTI_USER", 
        "MTS_USER", "HO_COURIER_NO", "HO_COURIER_DATE", "WAREHOUSE_DATE", 
        "OFFICE_DATE", "IRREG_REMAKS", "BPIK", "ZONE_USER_ENTRI", 
        "CORRECT_DESTINATION", "CORRECT_SERVICE", "CORRECT_AMOUNT", "HACB_NO", 
        "HACB_DATE", "HACB_USER", "HBAG_NO", "HBAG_DATE", "HBAG_USER", 
        "PICKUP_DATE", "PICKUP_STATUS", "PICKUP_COURIER_ID", "1ST_RUNSHEET_DATE", 
        "1ST_RUNSHEET_COURIERID", "URL_CHAT", "SINGLE_LEG", "LAST_DATE_DO", 
        "NO_RCW", "DATE_RCW", "USER_RCW", "DATE_LPR", "NO_LPR", "NO_RDO", 
        "DATE_RDO", "NO_DO", "PROJECT_KR", "HO_OFFICE_NO", "HO_OFFICE_DATE", 
        "LATEST_SM_ORIGIN", "LATEST_SM_DEST", "1ST_PREVIOUS_SM_ORIGIN", 
        "1ST_PREVIOUS_SM_DEST", "2ND_PREVIOUS_SM_ORIGIN", "2ND_PREVIOUS_SM_DEST", 
        "TGL_TARIK_REPORT"
    ]
    final_columns_order = [col for col in final_columns_order if col in df.columns]
    df = df[final_columns_order]

    # 11. Simpan ke Excel
    # Lewat helper: nilai teks berawalan '=' tidak boleh jadi rumus,
    # karena Excel akan menolak membuka file tanpa recovery.
    save_excel_without_formulas(df, output_excel_path)
    print(f"Proses selesai. Data telah diproses dan disimpan di: {output_excel_path}")

    return output_excel_path